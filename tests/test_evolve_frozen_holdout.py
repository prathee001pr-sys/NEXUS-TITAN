"""Frozen candidate separation and immutable holdout tests; no real data."""
from datetime import datetime, timedelta, timezone

import pytest

from nexus_titan.self_improvement import EvolutionAgentCoordinator, LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement import frozen_holdout as holdout
from nexus_titan.self_improvement import parameter_evolution as evo
from nexus_titan.self_improvement.research_campaign import campaign_data_sha256
from nexus_titan.self_improvement.experimentation import StrategyEvidence
from nexus_titan.self_improvement.agents import EvolutionAgentContext, ExperimentationAgent


def rows(day):
    start = datetime(2025, 1, day, 4, tzinfo=timezone.utc)
    return [dict(timestamp=(start+timedelta(minutes=i)).isoformat(), open=100+i%20,
                 high=102+i%20, low=98+i%20, close=100+i%20, volume=1000) for i in range(180)]


def config(data):
    return dict(data_sha256=campaign_data_sha256(data), contract_id="SYNTHETIC-FO",
                instrument_type="OPTIONS", family="ema", instrument_lot_size=25,
                starting_capital=100000, stop_loss_pct=2, max_new_trials=4)


def fixture_eval(monkeypatch, degrade=False):
    calls = []
    def evaluate(family, params, data, options):
        calls.append((params, data[0]["timestamp"]))
        score = 1.0 if params == evo._default(family) else (
            -1.0 if degrade and data[0]["timestamp"].startswith("2025-01-05") else 2.0)
        return StrategyEvidence(family, family, score, 40, 2.0, "ROBUST_CANDIDATE",
                                (score,)*3, "INDIAN_STATUTORY", options["instrument_type"])
    monkeypatch.setattr(evo, "_evaluate", evaluate)
    return calls


def freeze(store, later):
    discovery = rows(1)
    args = dict(campaign_settings=config(discovery), holdout_data_sha256=campaign_data_sha256(later))
    first = holdout.freeze_holdout_candidate(store, discovery, **args)
    assert first["status"] == "DISCOVERY_INCOMPLETE"
    return holdout.freeze_holdout_candidate(store, discovery, **args)


@pytest.mark.parametrize("degrade", [False, True])
def test_frozen_holdout_and_replay(tmp_path, monkeypatch, degrade):
    calls = fixture_eval(monkeypatch, degrade)
    path = tmp_path/"evolve.sqlite"
    store = LearningStore(path)
    later = rows(5)
    plan = freeze(store, later)
    assert plan["status"] == "FROZEN"
    assert all(stamp.startswith("2025-01-01") for _, stamp in calls)
    args = {k: plan[k] for k in ("plan_id", "plan_sha256")}
    report = holdout.evaluate_frozen_holdout(store, later, **args)
    assert report["disposition"] == ("REJECTED_OR_INSUFFICIENT" if degrade else "FURTHER_INDEPENDENT_REVIEW_ONLY")
    assert report["ablations"] and report["trial_id"] == plan["plan"]["trial_id"]
    assert not report["independent_test_verified"] and not report["strategy_promotion_authorized"]
    count = len(calls)
    replay = holdout.evaluate_frozen_holdout(LearningStore(path), later, **args)
    assert not replay["added"] and replay["result_sha256"] == report["result_sha256"]
    assert len(calls) == count


def test_holdout_pin_and_plan_replacement_rejected(tmp_path, monkeypatch):
    fixture_eval(monkeypatch)
    store = LearningStore(tmp_path/"evolve.sqlite")
    plan = freeze(store, rows(5))
    with pytest.raises(ValueError, match="cannot be changed"):
        holdout.freeze_holdout_candidate(store, rows(1), campaign_settings=config(rows(1)),
                                         holdout_data_sha256=campaign_data_sha256(rows(6)))
    with pytest.raises(ValueError, match="data digest"):
        holdout.evaluate_frozen_holdout(store, rows(6), plan_id=plan["plan_id"], plan_sha256=plan["plan_sha256"])


def test_embargo_blocks_before_evaluation(tmp_path, monkeypatch):
    calls = fixture_eval(monkeypatch)
    store = LearningStore(tmp_path/"evolve.sqlite")
    plan = freeze(store, rows(2))
    count = len(calls)
    with pytest.raises(ValueError, match="embargo"):
        holdout.evaluate_frozen_holdout(store, rows(2), plan_id=plan["plan_id"], plan_sha256=plan["plan_sha256"])
    assert len(calls) == count


def test_plan_tamper_and_agent_integration(tmp_path, monkeypatch):
    fixture_eval(monkeypatch)
    engine = TitanEvolveEngine(LearningStore(tmp_path/"evolve.sqlite"))
    plan = freeze(engine.store, rows(5))
    context = EvolutionAgentContext(engine, {"candles": rows(5),
        "frozen_holdout": {k: plan[k] for k in ("plan_id", "plan_sha256")}})
    report = ExperimentationAgent().run(context)
    assert report.status == "RESEARCH_ONLY" and not report.artifacts["paper_order_authorized"]
    assert engine.get_status()["proposals"] == 0
    context.payload["promote_skill"] = {"proposal_id": "fixture"}
    assert ExperimentationAgent().run(context).status == "PROMOTION_BLOCKED"
    with engine.store._connect() as db:
        db.execute("UPDATE learnings SET source='bad' WHERE topic=?", (holdout.PLAN,))
    with pytest.raises(ValueError, match="integrity"):
        holdout.evaluate_frozen_holdout(engine.store, rows(5), plan_id=plan["plan_id"], plan_sha256=plan["plan_sha256"])


def test_mixed_holdout_payload_has_no_specialist_side_effects(tmp_path, monkeypatch):
    calls = fixture_eval(monkeypatch)
    engine = TitanEvolveEngine(LearningStore(tmp_path / "evolve.sqlite"))
    later = rows(5)
    plan = freeze(engine.store, later)
    before = engine.get_status()
    evaluation_count = len(calls)

    outcomes = EvolutionAgentCoordinator(engine, llm_enabled=False).run_cycle({
        "candles": later,
        "frozen_holdout": {key: plan[key] for key in ("plan_id", "plan_sha256")},
        "performance_metrics": {"total_trades": 2, "max_drawdown_pct": 9},
        "learning_record": {"topic": "holdout", "content": "unreviewed holdout notes",
                            "source": "synthetic", "evidence": "test fixture"},
        "skill_idea": {"name": "Holdout skill", "instructions": "Review a synthetic sample."},
        "promote_skill": {"proposal_id": "fixture"},
    })
    by_id = {outcome.agent_id: outcome.status for outcome in outcomes}
    assert by_id["EXPERIMENTATION"] == "PROMOTION_BLOCKED"
    assert by_id["LEARNING_MEMORY"] == by_id["SELF_ANALYSIS"] == by_id["SKILL_DEVELOPMENT"] == "IDLE"
    assert by_id["VALIDATION_PROMOTION"] == "BLOCKED"
    assert engine.get_status() == before
    assert len(calls) == evaluation_count


def test_coordinator_freezes_evaluates_and_replays_after_restart(tmp_path, monkeypatch):
    calls = fixture_eval(monkeypatch)
    path = tmp_path / "evolve.sqlite"
    discovery, later = rows(1), rows(5)
    freeze_payload = {"candles": discovery, "freeze_holdout": {
        "campaign_settings": config(discovery),
        "holdout_data_sha256": campaign_data_sha256(later),
    }}

    def experiment(payload):
        engine = TitanEvolveEngine(LearningStore(path))
        outcomes = EvolutionAgentCoordinator(engine, llm_enabled=False).run_cycle(payload)
        assert len(outcomes) == 12
        assert engine.get_status()["active_skills"] == engine.get_status()["proposals"] == 0
        outcome = next(row for row in outcomes if row.agent_id == "EXPERIMENTATION")
        assert outcome.status == "RESEARCH_ONLY"
        assert outcome.artifacts["strategy_promotion_authorized"] is False
        return outcome.artifacts

    assert experiment(freeze_payload)["status"] == "DISCOVERY_INCOMPLETE"
    plan = experiment(freeze_payload)
    assert plan["status"] == "FROZEN"
    assert all(stamp.startswith("2025-01-01") for _, stamp in calls)
    holdout_payload = {"candles": later, "frozen_holdout": {
        key: plan[key] for key in ("plan_id", "plan_sha256")
    }}
    result = experiment(holdout_payload)
    assert result["ablations"] and result["paper_order_authorized"] is False
    evaluations = len(calls)
    replay = experiment(holdout_payload)
    assert replay["result_sha256"] == result["result_sha256"]
    assert replay["added"] is False and len(calls) == evaluations


def test_frozen_holdout_runs_real_backtest_on_later_synthetic_candles(tmp_path, monkeypatch):
    store = LearningStore(tmp_path / "evolve.sqlite")
    later = rows(5)
    with monkeypatch.context() as discovery_fixture:
        fixture_eval(discovery_fixture)
        plan = freeze(store, later)
    assert plan["status"] == "FROZEN"

    result = holdout.evaluate_frozen_holdout(
        store, later, plan_id=plan["plan_id"], plan_sha256=plan["plan_sha256"],
    )
    for evidence in (result["baseline"], result["candidate"]):
        assert evidence["instrument_type"] == "OPTIONS"
        assert evidence["cost_model"] == "INDIAN_STATUTORY"
        assert len(evidence["fold_returns_pct"]) == 3
    assert result["disposition"] == "REJECTED_OR_INSUFFICIENT"
    assert not result["candidate_reselected"]
    assert not result["independent_test_verified"]
    assert not result["live_trading_authorized"]


@pytest.mark.parametrize("field, value", [("paper_order_authorized", True),
    ("candidate_reselected", True), ("independent_test_verified", True),
    ("broker_orders_transmitted", False), ("trial_id", "wrong"),
    ("disposition", "APPROVED"), ("review", {}), ("holdout_data_sha256", "wrong")])
def test_replayed_receipt_requires_consistent_semantics(tmp_path, monkeypatch, field, value):
    import json
    fixture_eval(monkeypatch)
    store = LearningStore(tmp_path / "evolve.sqlite")
    later = rows(5)
    plan = freeze(store, later)
    args = {k: plan[k] for k in ("plan_id", "plan_sha256")}
    report = holdout.evaluate_frozen_holdout(store, later, **args)
    identity = report["result_id"]
    saved = store.get_learning(identity)
    body = json.loads(saved.content)
    body[field] = value
    with store._connect() as db:
        db.execute("UPDATE learnings SET content=?,source=? WHERE learning_id=?",
                   (holdout._json(body), holdout._digest(body), identity))
    with pytest.raises(ValueError, match="Holdout result"):
        holdout.evaluate_frozen_holdout(store, later, **args)
