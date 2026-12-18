"""Exact repository integration; not a substitute for independent market acceptance."""
import csv
from datetime import datetime, timedelta
import hashlib
import json
import sys

from scripts.run_agent_evaluation_v2 import synthetic
from scripts.run_agent_session_review import main
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore, _skill_digest, _skill_json


def test_real_replay_cli(tmp_path, monkeypatch):
    data = tmp_path/'market.csv'
    rows = []
    for day in range(8):
        for bar in synthetic(6281+day, 'UP' if day%2==0 else 'DOWN'):
            rows.append(bar | {'timestamp': (datetime.fromisoformat(bar['timestamp'])+timedelta(days=day)).isoformat()})
    with data.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    output = tmp_path/'review.json'
    monkeypatch.setattr(sys, 'argv', ['review', '--csv', str(data), '--output', str(output)])
    assert main()==0
    report=json.loads(output.read_text())
    assert report['source_sha256']==hashlib.sha256(data.read_bytes()).hexdigest()
    review=report['session_review']
    assert review['evaluated_sessions']==3 and review['opportunities']>0
    assert review['source']=='USER_SUPPLIED_UNVERIFIED' and review['operational_acceptance'] is False


def test_real_evolve_readonly_cli(tmp_path, monkeypatch):
    path=tmp_path/'learning.sqlite'
    store=LearningStore(path)
    body={'synthetic':True,'probe':'session-review'}
    record=LearningRecord('synthetic-session-review','fo-synthetic-closed-order-v1',_skill_json(body),
                          _skill_digest(body),'2026-01-01T00:00:00+00:00',0.,'synthetic test',('research-only','no-promotion'))
    trial=dict(title='Stress execution',hypothesis='Costs erase profit',metric='synthetic_net_paise',samples=1,
               before=10,after=-20,reasons=['NON_POSITIVE_STRESSED_NET'])
    added,ids=store.checkpoint_closed_trials([record],[trial])
    assert added==1
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    output=tmp_path/'priority.json'
    monkeypatch.setattr(sys,'argv',['review','--learning-db',str(path),'--trial',ids[0],'--output',str(output)])
    assert main()==0
    report=json.loads(output.read_text())['diagnostics']
    assert report['priorities'][0]['reason']=='NON_POSITIVE_STRESSED_NET'
    assert report['independent_evidence_count']==0 and not report['strategy_promotion_authorized']
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before


def _sessions(days=13):
    rows = []
    for i in range(days):
        for bar in synthetic(703+i, 'UP' if i%2 else 'DOWN')[:70]:
            stamp = datetime.fromisoformat(bar['timestamp']) + timedelta(days=i)
            rows.append(dict(bar, timestamp=stamp.isoformat()))
    return rows


def test_holdout_and_embargo_do_not_fit_the_policy():
    from scripts.run_agent_session_review import integrated_review
    from scripts.run_agent_evaluation_v2 import market_cohort_digest
    bars = _sessions()
    original = integrated_review(bars, 'USER_SUPPLIED_UNVERIFIED')['experiment']
    assert original['cohort_sha256'] == market_cohort_digest(bars)
    assert original['training_sessions'] == original['test_sessions'] == 6
    assert original['trained_through'] < original['embargo'] < original['first_test']
    assert {v['opportunities'] for v in original['scores'].values()} == {300}
    assert original['scores']['confirmation']['net_bps'] == original['scores']['calibration_only']['net_bps']
    for bar in bars[6*70:]:
        bar['close'] = bar['open']
    changed = integrated_review(bars, 'USER_SUPPLIED_UNVERIFIED')['experiment']
    assert changed['rules'] == original['rules']
    assert changed['policy_sha256'] == original['policy_sha256']
    assert changed['cohort_sha256'] != original['cohort_sha256']
    assert changed['verdict'] == 'REJECT_OR_MORE_EVIDENCE'


def test_incomplete_or_mislabeled_forecasts_cannot_enter_discovery():
    import pytest
    from scripts.run_agent_evaluation_v2 import replay
    from scripts.run_agent_cost_review import cost_guard_review
    bars = _sessions()
    events = replay(bars)
    with pytest.raises(ValueError, match='Incomplete'):
        cost_guard_review(bars, events[:-1], source='SYNTHETIC', experiment=True)
    events[-1]['up'] = not events[-1]['up']
    with pytest.raises(ValueError, match='Mismatched outcome'):
        cost_guard_review(bars, events, source='SYNTHETIC', experiment=True)


def test_frozen_session_cli_rejects_coverage_manipulation_and_replays(tmp_path, monkeypatch):
    from copy import deepcopy
    import pytest
    db = tmp_path/'session.sqlite'
    output = tmp_path/'session.json'
    monkeypatch.setattr(sys, 'argv', ['review', '--synthetic', '--learning-db', str(db),
                                      '--checkpoint', '--output', str(output)])
    assert main() == 0
    report = json.loads(output.read_text())
    evidence = report['experiment']
    assert evidence['source'] == 'SYNTHETIC' and not evidence['independent_market_validation']
    assert evidence['test_sessions'] == 40 and evidence['training_sessions'] == 40
    assert evidence['verdict'] == 'REJECT_OR_MORE_EVIDENCE'
    assert 'COVERAGE_COLLAPSE' in evidence['reasons'] and 'NET_CORRECT_LOSS' in evidence['reasons']
    assert evidence['scores']['learned']['net_bps']['10'] < evidence['scores']['cash']['net_bps']['10']
    assert evidence['scores']['learned']['accuracy'] > evidence['scores']['confirmation']['accuracy']
    assert evidence['lost_correct'] > evidence['avoided_errors']
    assert evidence['calibration_only_brier_intervals']['confirmation'][1] < 0
    store = LearningStore(db)
    receipt = store.checkpoint_session_experiment(evidence)
    assert receipt['previous_cohort_runs'] == 1 and not receipt['added']
    assert receipt['trial_ids'] == report['checkpoint']['trial_ids']
    trial = store.diagnostic_trial_review(receipt['trial_ids'][0])
    assert trial['result'] == 'REJECT' and not trial['strategy_promotion_authorized']
    calibration = store.diagnostic_trial_review(receipt['trial_ids'][1])
    assert calibration['result'] == 'REJECT' and calibration['trial']['after'] < calibration['trial']['before']
    assert 'UNCERTAIN_BRIER_GAIN_VS_PREVIOUS_CALIBRATION' in calibration['trial']['reasons']
    for key in ('operational_acceptance', 'paper_order_authorized', 'weight_change_authorized'):
        with pytest.raises(ValueError):
            store.checkpoint_session_experiment(dict(evidence, **{key:True}))
    tamper = deepcopy(evidence)
    tamper['scores']['learned']['calls'] += 10000
    with pytest.raises(ValueError, match='reconcile'):
        store.checkpoint_session_experiment(tamper)
    with pytest.raises(ValueError, match='different results'):
        store.checkpoint_session_experiment(dict(evidence, forecast_sha256='0'*64))
    with store._connect() as conn:
        assert conn.execute('SELECT count(*) FROM experiments').fetchone()[0] == 2
        assert conn.execute('SELECT count(*) FROM learnings').fetchone()[0] == 1


def test_closed_banknifty_fee_loss_drives_bounded_research_and_revalidates_parent(tmp_path):
    import runpy
    from pathlib import Path
    import pytest
    import sqlite3
    from scripts.run_agent_session_review import integrated_review
    from scripts.run_evolve_cohort_review import cohort_priorities
    from nexus_titan.self_improvement import TitanEvolveEngine

    h = runpy.run_path(str(Path(__file__).with_name('test_stage95_fo_closed_trade_pipeline.py')))
    env, pipeline = h['setup'](tmp_path, underlying='BANKNIFTY')
    op, _ = h['open_order'](env, pipeline, 'BANKNIFTY')
    h['fill_order'](env, pipeline, op)
    h['fill_order'](env, pipeline, op, fill_id='second')
    h['close_order'](env, pipeline, op.order_id, bid=550)
    h['close_order'](env, pipeline, op.order_id, operation_id='final', bid=550)
    path = tmp_path/'learning.sqlite'
    store = LearningStore(path)
    closed = pipeline.record_closed_experience(store)
    parents = closed['trial_ids']
    task, = cohort_priorities(store, parents)['proposed_experiments']
    assert task['metric'] == 'net_bps' and task['observed_cohorts'] == 0
    experiment = integrated_review(_sessions(), 'USER_SUPPLIED_UNVERIFIED')['experiment']
    with store._connect() as db:
        db.execute("""CREATE TRIGGER interrupt BEFORE INSERT ON experiments
                      WHEN NEW.metric_name = 'opportunity_brier_lower_is_better'
                      BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
    with pytest.raises(sqlite3.IntegrityError, match='interrupted'):
        store.checkpoint_session_experiment(experiment, parents)
    with store._connect() as db:
        assert db.execute('SELECT count(*) FROM experiments').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM learnings').fetchone()[0] == 1
        db.execute('DROP TRIGGER interrupt')
    receipt = LearningStore(path).checkpoint_session_experiment(experiment, parents)
    trial = receipt['trial_ids'][0]
    assert store.diagnostic_trial_review(trial)['trial']['diagnosis_ids'] == parents
    assert receipt['independent_evidence_count'] == 0
    with pytest.raises(PermissionError):
        TitanEvolveEngine(store).record_experiment(trial, 0, 2, 'accuracy', 100, True, True)
    with store._connect() as db:
        db.execute('UPDATE experiments SET out_of_sample=1 WHERE proposal_id=?', (parents[0],))
    with pytest.raises(ValueError, match='evidence changed'):
        LearningStore(path, read_only=True).diagnostic_trial_review(trial)
