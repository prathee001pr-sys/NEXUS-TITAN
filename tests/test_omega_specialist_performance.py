from copy import deepcopy
from datetime import datetime, timedelta, timezone
import pytest

from nexus_titan.intelligence.specialist_performance import evaluate_specialist_performance
from nexus_titan.self_improvement.agents import SelfAnalysisAgent, EvolutionAgentContext

A, B = "MOMENTUM", "TREND_REGIME"
BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def plan(n=30):
    events = []
    for i in range(n):
        outcome = i % 2 == 0
        start = BASE + timedelta(minutes=i)
        events.append(dict(event_id=f"e-{i}", regime="RANGE" if i < 15 else "TREND",
                           predicted_at=start.isoformat(), resolved_at=(start+timedelta(minutes=1)).isoformat(),
                           outcome=outcome, evidence_split="OUT_OF_SAMPLE",
                           probabilities={A: 0.9 if outcome else 0.1, B: 0.5}))
    return dict(event_definition="NEXT_MINUTE_UP", roles=[A, B], events=events)


def test_matched_scores_and_regime_support():
    r = evaluate_specialist_performance(plan())
    assert r["status"] == "READY_FOR_REVIEW"
    assert r["role_reports"][A]["overall"]["brier_score"] == pytest.approx(.01)
    assert r["role_reports"][B]["overall"]["brier_score"] == .25
    assert r["role_reports"][A]["by_regime"]["RANGE"]["status"] == "INSUFFICIENT_EVIDENCE"
    assert r["paired_comparisons"][0]["a_better_events"] == 30
    assert r["paired_comparisons"][0]["a_brier_advantage"] == pytest.approx(.24)
    assert not any(r[k] for k in ("independent_source_verified", "weight_change_authorized", "strategy_promotion_authorized", "live_trading_authorized"))


@pytest.mark.parametrize("n", [0, 1, 29])
def test_insufficient(n):
    r = evaluate_specialist_performance(plan(n))
    assert r["status"] == "INSUFFICIENT_EVIDENCE"
    assert r["matched_events"] == n


def test_canonical_order_and_timezone():
    p = plan(); r = evaluate_specialist_performance(p)
    p["roles"].reverse(); p["events"].reverse()
    p["events"][0]["predicted_at"] = datetime.fromisoformat(p["events"][0]["predicted_at"]).astimezone(timezone(timedelta(hours=5, minutes=30))).isoformat()
    assert evaluate_specialist_performance(p) == r


@pytest.mark.parametrize("bad", [True, -1, 2, float('nan'), float('inf'), "0.5", 10**1000])
def test_invalid_probabilities(bad):
    p = plan(1); p["events"][0]["probabilities"][A] = bad
    with pytest.raises(ValueError): evaluate_specialist_performance(p)


@pytest.mark.parametrize("change", ["overlap", "duplicate", "missing_role", "extra_role", "in_sample", "naive", "wrong_outcome", "extra_field", "duplicate_role", "unknown_role", "reversed_time"])
def test_invalid_matched_cohort(change):
    p = plan(2); a,b=p["events"]
    if change == "overlap": a["resolved_at"] = b["resolved_at"]
    if change == "duplicate": b["event_id"] = a["event_id"].upper()
    if change == "missing_role": b["probabilities"].pop(A)
    if change == "extra_role": b["probabilities"]["EVENT_CONTEXT"] = .5
    if change == "in_sample": b["evidence_split"] = "TRAIN"
    if change == "naive": b["predicted_at"] = BASE.replace(tzinfo=None).isoformat()
    if change == "wrong_outcome": b["outcome"] = 1
    if change == "extra_field": b["live_trading_authorized"] = True
    if change == "duplicate_role": p["roles"] = [A,A]
    if change == "unknown_role": p["roles"] = [A,"FAKE"]
    if change == "reversed_time": b["resolved_at"] = b["predicted_at"]
    with pytest.raises(ValueError): evaluate_specialist_performance(p)


def test_existing_agent_integration_is_read_only():
    # No engine is accessed by this deliberately isolated research branch.
    ctx = EvolutionAgentContext(None, {"specialist_performance_review":plan()})
    result = SelfAnalysisAgent().run(ctx)
    assert result.status == "RESEARCH_ONLY"
    assert result.artifacts == evaluate_specialist_performance(plan())
    assert ctx.shared == {}
    ctx.payload["performance_metrics"] = {}
    with pytest.raises(ValueError): SelfAnalysisAgent().run(ctx)


def test_cli(tmp_path):
    import json, subprocess, sys
    from pathlib import Path
    script = Path(__file__).resolve().parents[1] / "scripts/run_specialist_performance.py"
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan()))
    result = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == evaluate_specialist_performance(plan())
    path.write_text('{"roles":[],"roles":[]}')
    result = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, text=True)
    assert result.returncode == 2 and not result.stdout and 'Duplicate JSON key' in result.stderr
