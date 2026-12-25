"""Offline operator access to existing specialist reviews; no providers or agent execution."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'run_evolve_agents.py'


def invoke(path, plan, *args):
    return subprocess.run([sys.executable, str(SCRIPT), '--db', str(path),
                           '--review-plan', str(plan), *map(str, args)],
                          capture_output=True, text=True, timeout=30)


def event(store, status):
    store.audit('EVOLVE_AGENT_RUN', 'agent', 'DEEP_RESEARCH',
                {'status': status, 'duration_ms': 1, 'summary': 'synthetic'})


def test_offline_review_lifecycle(tmp_path):
    db, plan, out = tmp_path/'memory.db', tmp_path/'plan.json', tmp_path/'report.json'
    store = LearningStore(db)
    for _ in range(5):
        event(store, 'ERROR')
    def review(request):
        plan.write_text(json.dumps(request))
        result = invoke(db, plan, '--json-out', out)
        assert result.returncode == 0, result.stderr
        body = json.loads(result.stdout)
        assert json.loads(out.read_text()) == body
        assert body['provider_requests'] == 0 and not body['agent_cycle_executed']
        assert not body['live_trading_authorized'] and not body['strategy_promotion_authorized']
        return body['result']
    health = review({'operation': 'health', 'window': 5})
    assert len(health['agents']) == 12
    assert health['agents']['DEEP_RESEARCH']['error_events'] == 5
    task = next(t for t in review({'operation': 'checkpoint', 'window': 5})['tasks']
                if t['agent_id'] == 'DEEP_RESEARCH')
    request = {'operation': 'evaluate', 'learning_id': task['learning_id']}
    assert review(request)['disposition'] == 'AWAITING_FIXED_WINDOW'
    for _ in range(5):
        event(store, 'COMPLETED')
    result = review(request)
    assert result['disposition'] == 'LOWER_OBSERVED_ERROR_RATE'
    assert review(request) == {**result, 'added': False}
    assert TitanEvolveEngine(store).get_status()['proposals'] == 0
    assert review({'operation': 'health', 'window': 5})['agents']['DEEP_RESEARCH']['events'] == 5


@pytest.mark.parametrize('raw', ['{"operation":"health","operation":"checkpoint"}',
    '{"operation":"health","window":NaN}', '[]', '{"operation":"health","window":true}',
    '{"operation":"health","promote_skill":true}', '{"operation":"market_analyst_lineage","learning_id":"bad"}',
    ' '*65537])
def test_invalid_review_plans_fail_closed(tmp_path, raw):
    db, plan = tmp_path/'memory.db', tmp_path/'plan.json'
    store = LearningStore(db)
    plan.write_text(raw)
    result = invoke(db, plan)
    assert result.returncode == 2
    assert not store.list_learnings()
    with store._connect() as conn:
        assert conn.execute('SELECT COUNT(*) FROM audit_log').fetchone()[0] == 0


@pytest.mark.parametrize('target', ['db', 'plan', 'wal', 'alias'])
def test_report_cannot_overwrite_inputs(tmp_path, target):
    db, plan = tmp_path/'memory.db', tmp_path/'plan.json'
    store = LearningStore(db)
    plan.write_text('{"operation":"health"}')
    alias = tmp_path/'alias.json'
    alias.hardlink_to(db)
    outputs = {'db': db, 'plan': plan, 'wal': Path(str(db)+'-wal'), 'alias': alias}
    before = (db.read_bytes(), plan.read_bytes())
    result = invoke(db, plan, '--json-out', outputs[target])
    assert result.returncode == 2
    assert (db.read_bytes(), plan.read_bytes()) == before
    assert not store.list_learnings()


def test_review_cannot_mix_cycle_inputs(tmp_path):
    db, plan = tmp_path/'memory.db', tmp_path/'plan.json'
    plan.write_text('{"operation":"health"}')
    assert invoke(db, plan, '--capital', 10000).returncode == 2
    assert not db.exists()
