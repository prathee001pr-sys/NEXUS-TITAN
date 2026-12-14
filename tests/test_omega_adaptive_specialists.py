from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys

import pytest
from nexus_titan.intelligence.adaptive_specialists import evaluate_adaptive_specialists
from nexus_titan.self_improvement.agents import (SelfAnalysisAgent, EvolutionAgentContext,
                                                  EvolutionAgentCoordinator)
from test_omega_specialist_performance import plan, A, B


def test_adaptive_gain_against_matched_benchmarks():
    p = plan(100)
    r = evaluate_adaptive_specialists(p)
    assert r['warmup_events'] == 30
    assert r['overall']['samples'] == 70
    assert r['overall']['adaptive_brier'] < r['overall']['equal_brier'] < .25
    assert r['status'] == 'HISTORICAL_GAIN_FOR_REVIEW'
    assert not any(r[k] for k in ('independent_source_verified', 'weight_change_authorized',
                                  'strategy_promotion_authorized', 'live_trading_authorized'))
    for row in r['evaluated_events']:
        assert sum(row['weights'].values()) == pytest.approx(1)
        assert all(.25 <= w <= .75 for w in row['weights'].values())
        assert row['weights'][A] > row['weights'][B]
        assert datetime.fromisoformat(row['history_last_resolved_at']) <= datetime.fromisoformat(row['predicted_at'])
        assert 30 <= row['history_count'] <= 60


@pytest.mark.parametrize('n', [0, 1, 29, 30, 31, 59])
def test_insufficient_evidence(n):
    r = evaluate_adaptive_specialists(plan(n))
    assert r['status'] == 'INSUFFICIENT_EVIDENCE'
    assert r['overall']['samples'] == max(0, n-30)


def test_equal_models_no_demonstrated_gain():
    p = plan(80)
    for event in p['events']:
        event['probabilities'] = {A: .5, B: .5}
    r = evaluate_adaptive_specialists(p)
    assert r['status'] == 'NO_DEMONSTRATED_GAIN'
    assert r['overall']['adaptive_brier'] == r['overall']['equal_brier'] == .25


def test_past_forecasts_invariant_to_future_outcomes():
    p = plan(100)
    original = evaluate_adaptive_specialists(p)['evaluated_events']
    for e in p['events'][60:]:
        e['outcome'] = not e['outcome']
    changed = evaluate_adaptive_specialists(p)['evaluated_events']
    assert changed[:30] == original[:30]
    assert changed[30]['weights'] == original[30]['weights']
    assert changed[30]['adaptive_probability'] == original[30]['adaptive_probability']
    assert changed[31]['weights'] != original[31]['weights']


def test_prefix_and_input_order_invariance():
    p = plan(100)
    r = evaluate_adaptive_specialists(p)
    prefix = deepcopy(p); prefix['events'] = prefix['events'][:65]
    assert evaluate_adaptive_specialists(prefix)['evaluated_events'] == r['evaluated_events'][:35]
    p['events'].reverse(); p['roles'].reverse()
    assert evaluate_adaptive_specialists(p) == r


def test_regime_fallback_and_history_window():
    p = plan(120)
    r = evaluate_adaptive_specialists(p)['evaluated_events']
    assert r[0]['history_scope'] == 'GLOBAL'
    assert r[15]['history_scope'] == 'REGIME'
    assert r[-1]['history_count'] == 60


def test_regime_shift_changes_preference():
    p = plan(160)
    for i, e in enumerate(p['events']):
        e['regime'] = 'FIRST' if i < 80 else 'SECOND'
        if i >= 80:
            e['probabilities'][B], e['probabilities'][A] = e['probabilities'][A], .5
    rows = evaluate_adaptive_specialists(p)['evaluated_events']
    assert rows[0]['weights'][A] > rows[0]['weights'][B]
    assert rows[-1]['weights'][B] > rows[-1]['weights'][A]


@pytest.mark.parametrize('bad', ['overlap', 'missing', 'invalid_probability', 'wrong_split', 'duplicate'])
def test_invalid_inputs(bad):
    p = plan(40); a, b = p['events'][:2]
    if bad == 'overlap': a['resolved_at'] = b['resolved_at']
    if bad == 'missing': a['probabilities'].pop(A)
    if bad == 'invalid_probability': a['probabilities'][A] = float('nan')
    if bad == 'wrong_split': a['evidence_split'] = 'TRAIN'
    if bad == 'duplicate': b['event_id'] = a['event_id'].upper()
    with pytest.raises(ValueError): evaluate_adaptive_specialists(p)


def test_agent_read_only_and_mixed_request_rejected():
    ctx = EvolutionAgentContext(None, {'adaptive_specialist_review': plan(60)})
    r = SelfAnalysisAgent().run(ctx)
    assert r.status == 'RESEARCH_ONLY' and ctx.shared == {}
    assert r.artifacts == evaluate_adaptive_specialists(plan(60))
    ctx.payload['promote_skill'] = {}
    with pytest.raises(ValueError): SelfAnalysisAgent().run(ctx)
    coordinator = EvolutionAgentCoordinator(None, llm_enabled=False)
    with pytest.raises(ValueError): coordinator.run_cycle(ctx.payload)
    with pytest.raises(ValueError): coordinator.run_cycle({'adaptive_specialist_review': None})


def test_cli(tmp_path):
    path = tmp_path/'plan.json'; path.write_text(json.dumps(plan(100)))
    script = Path(__file__).resolve().parents[1]/'scripts/run_specialist_performance.py'
    run = subprocess.run([sys.executable, str(script), '--adaptive', str(path)], capture_output=True, text=True, check=True)
    assert json.loads(run.stdout) == evaluate_adaptive_specialists(plan(100))
    path.write_text('{"roles":[],"roles":[]}')
    run = subprocess.run([sys.executable, str(script), '--adaptive', str(path)], capture_output=True, text=True)
    assert run.returncode == 2 and not run.stdout


def test_coordinator_runs_existing_roster_without_promotion(tmp_path):
    from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine
    engine = TitanEvolveEngine(LearningStore(tmp_path/'review.sqlite'))
    coordinator = EvolutionAgentCoordinator(engine, llm_enabled=False)
    outcomes = coordinator.run_cycle({'adaptive_specialist_review': plan(80)})
    assert len(outcomes) == 12
    assert all(o.status not in ('ERROR', 'PROMOTED') for o in outcomes)
    result = next(o for o in outcomes if o.agent_id == 'SELF_ANALYSIS')
    assert result.status == 'RESEARCH_ONLY'
    assert result.artifacts == evaluate_adaptive_specialists(plan(80))
    assert next(o for o in outcomes if o.agent_id == 'VALIDATION_PROMOTION').status == 'BLOCKED'


def test_frozen_role_and_mixture_use_only_resolved_history():
    p = plan(130)
    for i, event in enumerate(p['events']):
        event['regime'] = 'OLD' if i < 65 else 'NEW'
        if i >= 30:
            event['probabilities'][A], event['probabilities'][B] = .5, event['probabilities'][A]
    result = evaluate_adaptive_specialists(p)
    assert result['frozen_role'] == A
    assert result['overall']['frozen_brier'] == .25
    assert result['matched_fixed_lanes'][B]['brier_score'] == pytest.approx(.01)
    assert result['mixture_review'] == 'REJECT'
    start = result['evaluated_events'][35]
    assert start['mixture_history_count'] == 0
    assert start['mixture_probability'] == pytest.approx((.5 + .1 + .5) / 3)
    p['events'][65]['outcome'] = not p['events'][65]['outcome']
    changed = evaluate_adaptive_specialists(p)
    assert changed['frozen_role'] == A
    assert changed['evaluated_events'][35]['mixture_probability'] == start['mixture_probability']
    assert changed['evaluated_events'][36]['mixture_probability'] != result['evaluated_events'][36]['mixture_probability']


def test_no_matched_scores_before_warmup():
    report = evaluate_adaptive_specialists(plan(30))
    assert report['frozen_role'] is None and report['overall']['mixture_brier'] is None
    assert all(v['samples'] == 0 for v in report['matched_fixed_lanes'].values())
    assert report['mixture_review'] == report['fixed_lane_review'] == 'INSUFFICIENT_EVIDENCE'


def test_regime_comparisons_expose_sparse_and_losing_windows():
    p = plan(100)
    for i, event in enumerate(p['events']):
        event['regime'] = 'RARE' if i >= 95 else 'MAIN'
    report = evaluate_adaptive_specialists(p)
    assert report['underpowered_regimes'] == ['RARE']
    assert report['mixture_regressions'] == ['MAIN']
    assert report['mixture_review'] == 'REJECT'


def test_local_specialization_is_causal_and_cannot_hide_fixed_lane_regression():
    p = plan(140)
    for i, event in enumerate(p['events']):
        event['regime'] = 'FIRST' if i < 70 else 'SECOND'
        if i >= 70:
            event['probabilities'][B], event['probabilities'][A] = event['probabilities'][A], .5
    result = evaluate_adaptive_specialists(p)
    rows = result['evaluated_events']
    assert rows[0]['local_leaders'] == [A]
    assert rows[40]['local_leaders'] == []
    assert rows[40]['local_probability'] == rows[40]['mixture_probability']
    assert rows[70]['local_leaders'] == [B]
    assert result['by_regime']['SECOND']['best_fixed_brier'] == pytest.approx(.01)
    assert 'SECOND' in result['local_regressions'] and result['local_review'] == 'REJECT'
    p['events'][100]['outcome'] = not p['events'][100]['outcome']
    changed = evaluate_adaptive_specialists(p)['evaluated_events']
    assert rows[70]['local_probability'] == changed[70]['local_probability']


def test_tied_local_specialists_are_averaged_without_role_order_bias():
    p = plan(100)
    for event in p['events']:
        event['probabilities'][B] = event['probabilities'][A]
    report = evaluate_adaptive_specialists(p)
    assert report['evaluated_events'][-1]['local_leaders'] == sorted([A,B])
    assert report['local_review'] == 'REJECT'
