"""Frozen candidate separation and immutable holdout tests; no real data."""
from datetime import datetime, timedelta, timezone

import pytest

from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine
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
