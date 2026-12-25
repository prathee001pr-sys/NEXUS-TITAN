"""Synthetic acceptance for legacy/new review receipts on the reconciled API."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from nexus_titan.self_improvement.agents import EvolutionAgentContext, EvolutionAgentCoordinator, LearningMemoryAgent
from nexus_titan.self_improvement.decision_alternatives import review_decision_alternatives, decision_source_lineage
from nexus_titan.self_improvement.decision_memory import decision_review_lineage
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.research_campaign import campaign_data_sha256, _digest, _json

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'run_evolve_agents.py'


def inputs(instrument):
    start = datetime(2025, 1, 1, 4, tzinfo=timezone.utc)
    bars = [dict(timestamp=(start + timedelta(minutes=i)).isoformat(), open=100+i%9,
                 high=101+i%9, low=99+i%9, close=100+i%9, volume=1000) for i in range(120)]
    return bars, dict(data_sha256=campaign_data_sha256(bars), contract_id='SYNTHETIC-TEST',
                      instrument_type=instrument, decision_index=20, horizon_bars=5,
                      starting_capital=100000, instrument_lot_size=5, stop_loss_pct=2,
                      dataset_class='SYNTHETIC_SMOKE_FIXTURE')


def legacy_fixture(store, report):
    # Construct an archived v1-shaped synthetic receipt; never relabel it as v2.
    raw = store.get_learning(report['record_id'])
    body = json.loads(raw.content)
    body['scope'] = dict(report['scope'])
    body['scope']['schema'] = 'titan.evolve.fo-decision-alternatives.v1'
    del body['scope']['window_sha256']
    for alt in body['alternatives'].values():
        del alt['intrabar_stops']
        del alt['trade_log_sha256']
    identity = 'fo-decision-review:' + _digest(body['scope'])
    store.add_learnings_once([LearningRecord(identity, raw.topic, _json(body), _digest(body),
                                               raw.learned_at, 0.0, raw.evidence, raw.tags)])
    return identity


def invoke(db, request, tmp_path, *extra):
    plan = tmp_path / 'review-plan.json'
    plan.write_text(json.dumps(request))
    return subprocess.run([sys.executable, str(SCRIPT), '--db', str(db), '--review-plan', str(plan), *extra],
                          capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize('instrument', ['FUTURES', 'OPTIONS'])
def test_dual_receipt_graph_preserves_deduplication_and_source_lineage(tmp_path, instrument):
    db = tmp_path/'memory.db'
    store = LearningStore(db)
    bars, settings = inputs(instrument)
    first = review_decision_alternatives(store, bars, **settings)
    subset = bars[4:]
    second = review_decision_alternatives(store, subset, **(settings | {
        'decision_index':16, 'data_sha256':campaign_data_sha256(subset)}))
    assert not second['added'] and second['source_added'] and second['record_id'] == first['record_id']
    assert len(store.list_learnings(topic='fo-decision-alternatives')) == 1
    assert decision_source_lineage(store, second['source_id'])['record_id'] == first['record_id']
    legacy = legacy_fixture(store, first)
    before = db.read_bytes()
    for identity, is_legacy in [(legacy, True), (first['record_id'], False)]:
        archive = LearningStore(db, read_only=True)
        coordinator = EvolutionAgentCoordinator(TitanEvolveEngine(archive), llm_enabled=False)
        request = {'operation':'decision_lineage', 'learning_id':identity}
        result = coordinator.run_improvement_review(request)
        assert result['provider_requests'] == 0 and not result['agent_cycle_executed']
        graph = result['result']
        assert len(graph['nodes']) == 5 and len(graph['edges']) == 4
        assert graph['source_attachment_needed_for_dataset'] is not is_legacy
        assert graph['nodes'][1]['kind'] == ('dataset_digest' if is_legacy else 'window_digest')
        assert graph['independent_evidence_count'] == 0
        assert not graph['dataset_authenticated'] and not graph['scores_recomputed']
        assert not graph['paper_order_authorized'] and not graph['live_trading_authorized']
        ctx = EvolutionAgentContext(coordinator.engine, {'memory_lineage_id':identity})
        assert LearningMemoryAgent().run(ctx).artifacts['research_lineage'] == graph
        assert ctx.shared['memory_references'] == []
        out = invoke(db, request, tmp_path)
        assert out.returncode == 0, out.stderr
        assert json.loads(out.stdout) == result
    assert db.read_bytes() == before
    assert len(store.list_learnings(topic='fo-decision-source')) == 2
    assert len(store.list_learnings(topic='fo-decision-alternatives')) == 2


@pytest.mark.parametrize('mutation', ['content','scope','authority','schema','tags'])
def test_graph_rejects_modified_archive(tmp_path, mutation):
    store = LearningStore(tmp_path/'memory.db')
    bars, settings = inputs('FUTURES')
    receipt = review_decision_alternatives(store,bars,**settings)
    identity = receipt['record_id']
    body = json.loads(store.get_learning(identity).content)
    with store._connect() as conn:
        if mutation == 'tags':
            conn.execute('UPDATE learnings SET tags_json=? WHERE learning_id=?', ('[]',identity))
        else:
            if mutation == 'scope': body['scope']['window_sha256'] = '0'*64
            if mutation == 'schema': body['scope']['schema'] = 'unknown'
            if mutation == 'authority': body['paper_order_authorized'] = True
            if mutation == 'content': body['alternatives']['LONG']['net_pnl'] += 1
            source = store.get_learning(identity).source if mutation == 'content' else _digest(body)
            conn.execute('UPDATE learnings SET content=?,source=? WHERE learning_id=?',(_json(body),source,identity))
    with pytest.raises(ValueError,match='integrity'):
        decision_review_lineage(store,identity)


@pytest.mark.parametrize('initial',[None,b'',b'invalid database'])
def test_readonly_plan_does_not_initialize_bad_archive(tmp_path, initial):
    db = tmp_path/'archive.db'
    if initial is not None: db.write_bytes(initial)
    result = invoke(db,{'operation':'health'},tmp_path)
    assert result.returncode == 2
    assert (db.read_bytes() if db.exists() else None) == initial


def test_ambiguous_source_and_review_request_rejected(tmp_path):
    db = tmp_path/'memory.db'; LearningStore(db)
    request = {'operation':'decision_lineage','source_id':'x','learning_id':'y'}
    assert invoke(db,request,tmp_path).returncode == 2
    result = invoke(db,{'operation':'health'},tmp_path,'--decision-source-id','x')
    assert result.returncode == 2
