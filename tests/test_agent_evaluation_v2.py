import csv
from datetime import datetime, timedelta
from copy import deepcopy
import json
import pytest
from scripts.run_agent_evaluation_v2 import (synthetic, replay, compare, metrics, consensus_matrix,
    adaptive_probe, load_csv, run, SEEDS, REGIMES)
from nexus_titan.intelligence.adaptive_specialists import evaluate_adaptive_specialists


@pytest.mark.parametrize('regime', REGIMES)
def test_fixed_candidate_causal_and_matched(regime):
    rows = synthetic(SEEDS[0],regime)
    events = replay(rows)
    assert len(events)==220
    assert replay(rows[:100])==events[:80]
    assert all(e['candidate'] in (e['baseline'],'HOLD') for e in events)
    report = compare(events)
    assert report['candidate']['coverage'] <= report['original']['coverage']
    assert report['shared_original']==report['shared_candidate']


def test_gap_and_flat_metrics():
    rows = synthetic(SEEDS[0],'UP')[:42]
    for row in rows[21:]:
        row['timestamp']=(datetime.fromisoformat(row['timestamp'])+timedelta(hours=1)).isoformat()
    assert len(replay(rows))==2
    assert metrics([], 'baseline')['hit_rate'] is None


def test_every_lane_can_withhold_consensus():
    cases=consensus_matrix()
    assert len(cases)==20 and all(c['passed'] for c in cases)
    assert sum(c['actual']=='TRADE CANDIDATE' for c in cases)==2


def test_adaptive_causal_regime_probe():
    plan=adaptive_probe()
    rows=evaluate_adaptive_specialists(plan)['evaluated_events']
    assert len(rows)==150
    assert all(sum(r['weights'].values())==pytest.approx(1) for r in rows)
    assert all(r['history_last_resolved_at']<=r['predicted_at'] for r in rows)
    changed=deepcopy(plan)
    changed['events'][90]['outcome']=not changed['events'][90]['outcome']
    altered=evaluate_adaptive_specialists(changed)['evaluated_events']
    assert altered[:60]==rows[:60]
    assert altered[60]['weights']==rows[60]['weights']
    assert altered[60]['adaptive_probability']==rows[60]['adaptive_probability']


@pytest.mark.parametrize('invalid',[None,'duplicate','nan','high','short','naive','negative_volume','extra_field'])
def test_csv_boundaries(tmp_path,invalid):
    rows=synthetic(SEEDS[0],'UP')[:30]
    if invalid=='duplicate': rows[1]['timestamp']=rows[0]['timestamp']
    if invalid=='nan': rows[0]['close']=float('nan')
    if invalid=='high': rows[0]['high']=1
    if invalid=='short': rows=rows[:20]
    if invalid=='naive': rows[0]['timestamp']=rows[0]['timestamp'][:19]
    if invalid=='negative_volume': rows[0]['volume']=-1
    if invalid=='extra_field':
        for row in rows: row['extra']='bad'
    path=tmp_path/'input.csv'
    with path.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    if invalid is None:
        result,digest=load_csv(path)
        assert result==rows and len(digest)==64
    else:
        with pytest.raises(ValueError):load_csv(path)


def test_complete_report_is_offline(tmp_path):
    r=run()
    assert sum(g['original']['eligible'] for g in r['market'].values())==3960
    assert len(r['risk'])==9 and all(c['passed'] for c in r['risk'])
    assert r['evolve']['status']=='FIXED_SYNTHETIC_CYCLE_PASSED'
    assert r['evolve']['observed_specialists']==12
    assert r['specialist_performance']['matched_events']==180
    assert r['adaptive']['overall']['samples']==150
    assert not any(r[k] for k in ('real_market_data_verified','weight_change_authorized','strategy_promotion_authorized','paper_order_authorized','live_trading_authorized','broker_orders_transmitted'))
    json.dumps(r,allow_nan=False)
    _verify_trial_recovery(tmp_path, r)


def _verify_trial_recovery(tmp_path, report):
    import sqlite3
    from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine, EvolutionAgentCoordinator

    path = tmp_path / "learning.sqlite"
    store = LearningStore(path)
    with store._connect() as db:
        db.execute("""CREATE TRIGGER interrupted BEFORE INSERT ON experiments
                      BEGIN SELECT RAISE(ABORT, 'interrupted'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        store.checkpoint_agent_evaluation(report)
    with store._connect() as db:
        for table in ("learnings", "proposals", "experiments", "audit_log"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        db.execute("DROP TRIGGER interrupted")
    receipt = store.checkpoint_agent_evaluation(report)
    assert receipt["previous_cohort_runs"] == 0 and receipt["added"]
    ids = receipt["trial_ids"]
    assert len(set(ids)) == 5
    replay = LearningStore(path).checkpoint_agent_evaluation(report)
    assert not replay["added"] and replay["trial_ids"] == ids
    engine = TitanEvolveEngine(LearningStore(path, read_only=True))
    coordinator = EvolutionAgentCoordinator(engine, llm_enabled=False)
    for trial_id in ids:
        plan = {"operation": "diagnostic_trial", "proposal_id": trial_id}
        review = coordinator.run_improvement_review(plan)
        assert review["provider_requests"] == 0
        body = review["result"]
        assert body["learning_id"] == receipt["learning_id"]
        assert body["result"] == "REJECT" and body["trial"]["samples"] == 880
        assert body["independent_evidence_count"] == 0 and not body["weight_change_authorized"]
    from scripts.run_agent_evaluation_v2 import follow_up
    from nexus_titan.self_improvement.agents import LearningMemoryAgent, EvolutionAgentContext
    with pytest.raises(ValueError, match="distinct"):
        follow_up(path, [trial_id, trial_id])
    result = follow_up(path, [trial_id])
    child, = result['proposals']
    assert child['added'] and child['result'] == 'REJECT'
    assert result['decision_latency_ns']['samples'] == 1980
    assert not store.checkpoint_calibration_trials(result['comparisons'])[0]['added']
    context = EvolutionAgentContext(engine, {'memory_lineage_id': child['proposal_id']})
    lineage = LearningMemoryAgent().run(context).artifacts['research_lineage']
    assert lineage['trial']['parent_proposal_id'] == trial_id and not context.shared['memory_references']
    assert lineage['trial']['samples'] == 1100 and lineage['independent_evidence_count'] == 0
    with pytest.raises(ValueError, match="unique frozen"):
        follow_up(path, [child['proposal_id']])
    with store._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM experiments").fetchone()[0] == 6
        assert db.execute("SELECT COUNT(*) FROM skills").fetchone()[0] == 0
        db.execute("UPDATE experiments SET out_of_sample=1 WHERE proposal_id=?", (trial_id,))
    with pytest.raises(ValueError, match="evidence changed"):
        store.diagnostic_trial_review(child['proposal_id'])
    with pytest.raises(ValueError, match="evidence changed"):
        coordinator.run_improvement_review(plan)
    with pytest.raises(ValueError, match="evidence changed"):
        store.checkpoint_agent_evaluation(report)


def test_walk_forward_excludes_target_and_resets_history():
    rows = synthetic(SEEDS[0], 'UP')
    original = replay(rows)
    assert original[0]['prior_calls'] == 0 and original[0]['reliability'] == .5
    assert original[-1]['prior_calls'] == 60
    altered = deepcopy(rows)
    altered[100]['close'] = altered[100]['low']
    changed = replay(altered)
    assert original[80]['up'] != changed[80]['up']
    assert changed[80] == dict(original[80], up=changed[80]['up'])
    assert changed[81]['reliability'] < original[81]['reliability']
    for bar in rows[100:]:
        bar['timestamp'] = (datetime.fromisoformat(bar['timestamp']) + timedelta(days=1)).isoformat()
    assert replay(rows)[80:] == replay(rows[100:])


def test_walk_forward_rejects_coverage_loss_and_confidence_regression():
    from scripts.run_agent_evaluation_v2 import review_challenger
    events = replay(synthetic(SEEDS[0], 'UP'))
    for event in events[:100]:
        event['challenger'] = 'HOLD'
    for event in events[100:]:
        event['reliability'] = .51
    review = review_challenger(events)
    assert review['withheld'] == 100
    assert review['matched_original']['scored'] == review['challenger']['scored'] == 120
    assert set(review['rejection_reasons']) == {
        'COVERAGE_LOSS', 'FEWER_NET_CORRECT', 'WORSE_MATCHED_BRIER', 'WORSE_MATCHED_CALIBRATION'}
    assert review_challenger([])['rejection_reasons'] == ['INSUFFICIENT_MATCHED_CALLS']


def test_synthetic_audit_retains_neutral_benchmark_and_conservative_verdict():
    from scripts.run_agent_evaluation_v2 import AUDIT_SEEDS, audit_paths
    assert set(AUDIT_SEEDS).isdisjoint(SEEDS)
    for regime in ('RANDOM', 'HIGH_VOL'):
        audit = audit_paths(regime)
        assert audit['verdict'] == 'REJECT'
        assert 'NO_GAIN_VS_NEUTRAL' in audit['reasons']
    assert audit_paths('RANGE')['verdict'] == 'INSUFFICIENT_EVIDENCE'
    reversal = audit_paths('REVERSAL')
    assert reversal['verdict'] == 'DESCRIPTIVE_GAIN_ONLY'
    for path in reversal['paths'].values():
        assert path['challenger']['hit_rate'] >= path['original']['hit_rate']
        assert path['challenger']['rule_score_brier'] < path['matched_original']['rule_score_brier']


def test_fixed_lanes_match_post_warmup_identity_even_if_input_reordered():
    from scripts.run_agent_evaluation_v2 import specialist_benchmarks, SPECIALIST_ROLES
    plan = adaptive_probe(lagged=True)
    forecasts = plan['events'][30:]
    plan['events'].reverse()
    _, report = specialist_benchmarks(plan)
    assert set(report['matched_fixed_lanes']) == set(SPECIALIST_ROLES)
    assert report['overall']['equal_brier'] != .25
    assert report['overall']['gain_vs_equal'] > 0
    assert report['overall']['gain_vs_best_fixed_lane'] < 0
    assert report['fixed_lane_review'] == 'REJECT'
    for role, lane in report['matched_fixed_lanes'].items():
        assert lane['samples'] == report['overall']['samples'] == len(forecasts)
        loss = sum((e['probabilities'][role] - e['outcome'])**2 for e in forecasts)
        assert lane['brier_score'] == pytest.approx(loss / len(forecasts))
    assert report['weight_change_authorized'] is False


def test_consensus_checks_direction_and_withholds_unsafe_majorities():
    cases = consensus_matrix()
    assert [c['action'] for c in cases[:2]] == ['BUY', 'SELL']
    assert all(c['action'] is None for c in cases[2:])
    assert sum(c['majority_matches_policy'] for c in cases) == 3


def test_csv_with_no_contiguous_window_cannot_report_success(tmp_path):
    rows = synthetic(SEEDS[0], 'UP')[:30]
    for i, row in enumerate(rows):
        row['timestamp'] = (datetime.fromisoformat(row['timestamp']) + timedelta(minutes=i)).isoformat()
    path = tmp_path / 'fragmented.csv'
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match='continuous'):
        run(path)


def test_uncertainty_gate_counts_abstentions_and_resets_after_gap():
    from scripts.run_agent_evaluation_v2 import uncertainty_review
    rows = synthetic(SEEDS[0], 'UP')
    for bar in rows[100:]:
        bar['timestamp'] = (datetime.fromisoformat(bar['timestamp']) + timedelta(days=1)).isoformat()
    events = replay(rows)
    assert all(e['guarded'] == 'HOLD' for e in events[:30] + events[80:110])
    assert events[30]['guarded'] == events[110]['guarded'] == 'BUY'
    report = uncertainty_review(events)
    assert report['directional']['scored'] == len(events) - 60
    expected = sum(.25 if e['guarded'] == 'HOLD' else (1-e['reliability'])**2 for e in events)
    assert report['guarded_brier'] == pytest.approx(expected / len(events))
    assert report['verdict'] == 'REJECT'  # losing coverage must be visible in the loss


def test_uncertainty_gate_cannot_claim_success_from_silence():
    from scripts.run_agent_evaluation_v2 import uncertainty_review
    events = replay(synthetic(SEEDS[0], 'RANGE'))
    report = uncertainty_review(events)
    assert report['verdict'] == 'INSUFFICIENT_EVIDENCE'
    assert report['guarded_brier'] == .25
    assert report['directional']['hit_rate'] is None
    assert uncertainty_review([])['guarded_brier'] is None


def _archive_fixture(tmp_path):
    from hashlib import sha256
    from scripts.run_agent_evaluation_v2 import SPECIALIST_ROLES
    bars = synthetic(93, 'UP')[:100]
    market = tmp_path / 'bars.csv'
    with market.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(bars[0]))
        writer.writeheader()
        writer.writerows(bars)
    digest = sha256(market.read_bytes()).hexdigest()
    rows = [dict(market_sha256=digest, predicted_at=bar['timestamp'], issued_at=bar['timestamp'],
                 role=role, evidence_sha256=sha256(f'{i}-{role}'.encode()).hexdigest(),
                 probability_up=.6)
            for i, bar in enumerate(bars[19:89]) for role in SPECIALIST_ROLES]
    return market, rows


def _write_forecasts(tmp_path, rows):
    path = tmp_path / 'archive.csv'
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def test_archive_joins_canonical_times_and_derives_labels_from_market(tmp_path):
    market, rows = _archive_fixture(tmp_path)
    rows[0]['predicted_at'] = rows[0]['predicted_at'].replace('+00:00', 'Z')
    result = run(market, _write_forecasts(tmp_path, rows[::-1]))
    archive = result['archived_forecasts']
    assert archive['coverage'] == 70/80
    assert archive['performance']['matched_events'] == 70
    assert archive['adaptive']['overall']['samples'] == 40
    assert archive['adaptive']['overall']['equal_brier'] == pytest.approx(.16)
    assert archive['performance']['input_sha256'] == archive['adaptive']['input_sha256']
    assert not archive['issuance_verified'] and not archive['independent_forecasts_verified']
    assert not result['real_market_data_verified'] and result['synthetic_weight_audit'] is None


@pytest.mark.parametrize('fault', ['digest', 'future', 'replay', 'missing', 'extra', 'duplicate',
                                   'nan', 'unmatched', 'naive', 'labels'])
def test_archive_blocks_leakage_and_invalid_evidence(tmp_path, fault):
    market, rows = _archive_fixture(tmp_path)
    if fault == 'digest':
        rows[0]['market_sha256'] = '0'*64
    if fault == 'future':
        rows[0]['issued_at'] = rows[8]['predicted_at']
    if fault == 'replay':
        rows[8]['evidence_sha256'] = rows[0]['evidence_sha256']
    if fault == 'missing':
        rows.pop()
    if fault == 'extra':
        rows[0]['role'] = 'UNDECLARED'
    if fault == 'duplicate':
        rows[0]['role'] = rows[1]['role']
    if fault == 'nan':
        rows[0]['probability_up'] = 'NaN'
    if fault == 'unmatched':
        rows[0]['predicted_at'] = '2030-01-01T13:00:00Z'
    if fault == 'naive':
        rows[0]['issued_at'] = rows[0]['issued_at'][:19]
    if fault == 'labels':
        rows[0]['outcome'] = True
    with pytest.raises(ValueError):
        run(market, _write_forecasts(tmp_path, rows))


def test_regime_ablation_uses_identical_forecasts_and_outcomes():
    from scripts.run_agent_evaluation_v2 import AUDIT_SEEDS, synthetic_weight_audit
    audit = synthetic_weight_audit()
    assert set(audit) == set(map(str, AUDIT_SEEDS))
    for path in audit.values():
        labelled, blind = path['labelled']['scores'], path['blind']['scores']
        for metric in ('samples', 'equal_brier', 'frozen_brier', 'neutral_brier'):
            assert labelled[metric] == blind[metric]
        assert labelled['mixture_brier'] != blind['mixture_brier']


def test_forecast_cli_protects_source_and_reports_coverage(tmp_path, monkeypatch):
    import sys
    from scripts.run_agent_evaluation_v2 import main
    market, rows = _archive_fixture(tmp_path)
    archive = _write_forecasts(tmp_path, rows)
    alias = tmp_path / 'alias.csv'
    alias.hardlink_to(archive)
    args = ['eval', '--csv', str(market), '--forecast-archive', str(archive), '--output']
    monkeypatch.setattr(sys, 'argv', args + [str(alias)])
    with pytest.raises(SystemExit):
        main()
    output = tmp_path / 'report.json'
    monkeypatch.setattr(sys, 'argv', args + [str(output)])
    assert main() == 0
    result = json.loads(output.read_text())
    assert result['archived_forecasts']['covered'] == 70
    assert not result['weight_change_authorized']


def test_archive_consensus_respects_conflicts_stale_and_uncertain_lanes(tmp_path):
    market, rows = _archive_fixture(tmp_path)
    rows[0]['probability_up'] = .1
    rows[8]['issued_at'] = rows[0]['issued_at']
    rows[16]['probability_up'] = .5
    output = run(market, _write_forecasts(tmp_path, rows[::-1]))
    review = output['archived_forecasts']['consensus']
    assert review['decisions'] == {'WAIT FOR CONFIRMATION': 3, 'TRADE CANDIDATE': 67}
    assert review['stale_lane_count'] == review['conflicting_events'] == 1
    assert review['withheld_events'] == 2
    assert review['unsafe_actions'] == review['false_signals'] == 0
    assert review['net_correct'] == 67 and review['majority_net_correct'] == 70
    assert review['coverage_all_eligible'] == 67/80
    assert sum(row['stale'] for row in review['lane_health'].values()) == 1
    assert sum(row['wrong'] for row in review['lane_health'].values()) == 1
    assert output['archived_forecasts']['excluded_stale'] == 1
    assert output['archived_forecasts']['adaptive']['overall']['samples'] == 39
    assert review['coverage'] == 67 / 70 and review['hit_rate'] == 1
    assert not review['paper_order_authorized'] and not review['independent_evidence_verified']


def test_selective_review_is_causal_and_scores_withheld_calls_at_neutral():
    from scripts.run_agent_evaluation_v2 import CHALLENGE_SEEDS, AUDIT_SEEDS, selective_review
    assert set(CHALLENGE_SEEDS).isdisjoint(SEEDS + AUDIT_SEEDS)
    rows = synthetic(CHALLENGE_SEEDS[0], 'REVERSAL')
    events = replay(rows)
    assert replay(rows[:121]) == events[:101]
    assert events[100]['selective'] == 'BUY'
    assert events[101]['selective'] == 'HOLD'
    assert all(e['selective'] in (e['challenger'], 'HOLD') for e in events)
    result = selective_review(events)
    retained = result['matched_previous']
    assert retained['scored'] == result['selective']['scored']
    n = retained['scored']
    assert result['filter_only_brier'] == pytest.approx(
        (n * retained['rule_score_brier'] + (len(events)-n)*.25) / len(events))
    assert 'MATCHED_CALIBRATION_REGRESSION' in result['reasons']


def test_noise_does_not_qualify_by_removing_calls():
    from scripts.run_agent_evaluation_v2 import challenge_paths
    for regime in ('HIGH_VOL', 'RANDOM'):
        report = challenge_paths(regime)
        assert 'COVERAGE_LOSS' in report['reasons']
        assert report['paths_passing'] == 0


def test_review_checkpoint_is_durable_deduplicated_and_isolated(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine, EvolutionAgentCoordinator
    from nexus_titan.self_improvement.agents import LearningMemoryAgent, EvolutionAgentContext

    market, rows = _archive_fixture(tmp_path)
    report = run(market, _write_forecasts(tmp_path, rows))
    db = tmp_path / 'memory.sqlite'
    store = LearningStore(db)
    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(store.checkpoint_agent_evaluation, [report, report]))
    assert sorted(r['previous_cohort_runs'] for r in results) == [0, 1]
    assert sum(r['added'] for r in results) == 1
    identity = results[0]['learning_id']
    engine = TitanEvolveEngine(LearningStore(db, read_only=True))
    coordinator = EvolutionAgentCoordinator(engine, llm_enabled=False)
    request = {'operation': 'agent_evaluation', 'learning_id': identity}
    response = coordinator.run_improvement_review(request)
    assert response['provider_requests'] == 0 and not response['agent_cycle_executed']
    body = response['result']
    assert body['consensus']['matched'] == 70 and body['independent_evidence_count'] == 0
    assert body['human_review_required'] and not body['strategy_promotion_authorized']
    context = EvolutionAgentContext(engine, {'memory_lineage_id': identity, 'memory_query': 'agent-evaluation'})
    assert LearningMemoryAgent().run(context).artifacts['research_lineage'] == body
    assert not context.shared['memory_references']
    with pytest.raises(ValueError, match='Diagnostic'):
        TitanEvolveEngine(store).propose_skill_draft('idea', 'description', 'review', 'reason', [identity])
    with store._connect() as conn:
        conn.execute("UPDATE learnings SET content='{}' WHERE learning_id=?", (identity,))
    with pytest.raises(ValueError, match='integrity'):
        coordinator.run_improvement_review(request)
    with pytest.raises(ValueError, match='different evidence'):
        store.checkpoint_agent_evaluation(report)


def test_cli_reuses_equivalent_cohort_and_preserves_last_good_output(tmp_path, monkeypatch):
    import sys
    from scripts.run_agent_evaluation_v2 import main
    market, _ = _archive_fixture(tmp_path)
    db, output = tmp_path / 'review.sqlite', tmp_path / 'report.json'
    cmd = ['eval', '--csv', str(market), '--learning-db', str(db), '--output']
    monkeypatch.setattr(sys, 'argv', cmd + [str(output)])
    assert main() == 0
    first = json.loads(output.read_text())
    market.write_text(market.read_text().replace('+00:00', 'Z'))
    assert main() == 0
    second = json.loads(output.read_text())
    assert first['source_sha256'] != second['source_sha256']
    assert first['checkpoint']['learning_id'] == second['checkpoint']['learning_id']
    assert not second['checkpoint']['added']
    assert second['checkpoint']['previous_cohort_runs'] == 1
    before = output.read_bytes()
    monkeypatch.setattr('scripts.run_agent_evaluation_v2.os.replace',
                        lambda *_: (_ for _ in ()).throw(OSError('write interrupted')))
    with pytest.raises(OSError, match='interrupted'):
        main()
    assert output.read_bytes() == before
    monkeypatch.setattr(sys, 'argv', cmd + [str(db) + '-wal'])
    with pytest.raises(SystemExit):
        main()


def test_frozen_benchmark_recomputes_pins_and_cost_gates(monkeypatch):
    from scripts import run_agent_evaluation_v2 as runner
    report = runner.frozen_benchmark()
    assert set(runner.BENCHMARK_SEEDS).isdisjoint(SEEDS + runner.AUDIT_SEEDS + runner.CHALLENGE_SEEDS)
    assert report['cohort_sha256'] == runner.BENCHMARK_PIN
    assert report['verdict'] == 'REJECT'
    up = report['regimes']['UP']['summary']
    assert up['after']['hit_rate'] == 1
    assert up['after']['net_paise'] < 0 and up['after']['fees_paise'] > 0
    assert 'NO_POSITIVE_NET_AFTER_COSTS' in up['rejection_reasons']
    reversal = report['regimes']['REVERSAL']['summary']
    assert reversal['after']['net_correct'] > reversal['before']['net_correct']
    assert 'MATCHED_CALIBRATION_REGRESSION' in reversal['rejection_reasons']
    for regime in ('HIGH_VOL', 'RANDOM'):
        group = report['regimes'][regime]
        assert group['summary']['before']['coverage'] == group['summary']['after']['coverage']
        assert 'BRIER_REGRESSION' in group['rejection_reasons']
    monkeypatch.setattr(runner, 'BENCHMARK_PIN', '0'*64)
    with pytest.raises(ValueError, match='Frozen inputs'):
        runner.frozen_benchmark()


def test_confirmation_is_causal_and_never_inverts_a_call():
    from scripts.run_agent_evaluation_v2 import _frozen_bars, BENCHMARK_SEEDS
    rows = _frozen_bars(BENCHMARK_SEEDS[0], 'REVERSAL')
    events = replay(rows)
    assert all(e['confirmation'] in (e['challenger'], 'HOLD') for e in events)
    rows[80]['close'] = rows[80]['low']
    assert replay(rows)[60]['confirmation_score'] == events[60]['confirmation_score']
    assert replay(rows)[60]['confirmation'] == events[60]['confirmation']


def test_disjoint_stress_score_preserves_coverage_and_reports_regression(monkeypatch):
    from scripts import run_agent_evaluation_v2 as runner
    reversal = runner.evaluate_followup('REVERSAL')
    stress = reversal['stress']['summary']
    assert stress['before']['eligible'] == 1100
    assert stress['before']['coverage'] == stress['after']['coverage']
    assert stress['after']['net_correct'] == stress['before']['net_correct']
    assert stress['path_brier_delta_range'][1] < 0
    assert stress['after']['calibration_error'] < stress['before']['calibration_error']
    assert stress['worst_path_drawdown_paise'] > 0
    assert 'NO_POSITIVE_NET_AFTER_COSTS' in reversal['reasons']
    random = runner.evaluate_followup('RANDOM')
    assert 'MATCHED_CALIBRATION_REGRESSION' in random['reasons']
    assert 'NO_NEUTRAL_GAIN' in random['reasons']
    monkeypatch.setitem(runner.FOLLOWUP_PINS, 'RANDOM', '0'*64)
    with pytest.raises(ValueError, match='Frozen confirmation'):
        runner.evaluate_followup('RANDOM')
    monkeypatch.setattr(runner, 'FOLLOWUP_SEEDS', runner.SEEDS)
    with pytest.raises(ValueError, match='Overlapping'):
        runner.evaluate_followup('RANDOM')


def test_confirmation_calibration_cannot_see_unresolved_bar_or_previous_session():
    from scripts import run_agent_evaluation_v2 as runner
    bars = runner._stress_bars(runner.FOLLOWUP_SEEDS[0], 'REVERSAL')
    base = replay(bars)
    changed = deepcopy(bars)
    changed[72]['close'] = changed[72]['low']
    assert replay(changed)[52]['calibrated_score'] == base[52]['calibrated_score']
    assert replay(bars[:72] + bars[80:])[52:] == replay(bars[80:])
    assert all(e['calibrated'] == e['confirmation'] for e in base)
    with pytest.raises(ValueError, match='entire decision'):
        runner._calibration_comparison([dict(base[0], calibrated='INVALID')])
