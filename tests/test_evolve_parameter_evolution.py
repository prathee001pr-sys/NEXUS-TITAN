"""Offline parameter mutation, lineage and real evaluator integration."""
from datetime import datetime, timedelta, timezone

import pytest

from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.agents import EvolutionAgentContext, ExperimentationAgent
from nexus_titan.self_improvement import parameter_evolution as evo
from nexus_titan.self_improvement.research_campaign import campaign_data_sha256
from nexus_titan.self_improvement.experimentation import StrategyEvidence


def data():
    start = datetime(2025, 1, 1, 4, tzinfo=timezone.utc)
    return [dict(timestamp=(start+timedelta(minutes=i)).isoformat(), open=100+i%20,
                 high=102+i%20, low=98+i%20, close=100+i%20, volume=1000) for i in range(180)]


def opts(rows):
    return dict(data_sha256=campaign_data_sha256(rows), contract_id="SYNTHETIC-FO",
                instrument_type="OPTIONS", family="ema", instrument_lot_size=25,
                starting_capital=100000, stop_loss_pct=2, max_new_trials=2)


def mock_evaluator(monkeypatch, good=True):
    calls = []
    def evaluate(family, params, rows, options):
        calls.append(dict(params))
        default = params == evo._default(family)
        score = 1.0 if default else (2.0 if good else -1.0)
        return StrategyEvidence(family, family, score, 40, 2.0, "ROBUST_CANDIDATE",
                                (score,)*3, "INDIAN_STATUTORY", options["instrument_type"])
    monkeypatch.setattr(evo, "_evaluate", evaluate)
    return calls


@pytest.mark.parametrize("family", sorted(evo.AXES))
def test_mutations_are_bounded_and_constructible(family):
    from nexus_titan.research.v6_strategies import AVAILABLE_STRATEGIES
    from dataclasses import replace
    defaults = evo._default(family)
    variants = evo._neighbors(family, defaults)
    assert 1 <= len(variants) <= 4
    for variant in variants:
        assert sum(variant[k] != defaults[k] for k in defaults) == 1
        for k, low, high, step in evo.AXES[family]:
            assert low <= variant[k] <= high
        assert replace(AVAILABLE_STRATEGIES[family](), **variant).name


def test_two_generation_lineage_and_restart(tmp_path, monkeypatch):
    rows = data()
    settings = opts(rows)
    calls = mock_evaluator(monkeypatch)
    path = tmp_path/"memory.sqlite"
    first = evo.run_parameter_evolution(LearningStore(path), rows, **settings)
    assert first["phase"] == "SEED_GENERATION" and first["new_trials"] == 2
    second = evo.run_parameter_evolution(LearningStore(path), rows, **settings)
    assert second["phase"] == "REFINEMENT_GENERATION" and second["new_trials"] == 2
    third = evo.run_parameter_evolution(LearningStore(path), rows, **(settings | {"max_new_trials": 4}))
    assert third["status"] == "COMPLETE"
    by_id = {r["trial_id"]: r for r in third["results"]}
    children = [r for r in third["results"] if r["spec"]["generation"] == 2]
    assert children and all(by_id[r["spec"]["parent_trial_id"]]["spec"]["generation"] == 1 for r in children)
    assert len({evo._json(p) for p in calls}) == len(calls)
    replay = evo.run_parameter_evolution(LearningStore(path), rows, **settings)
    assert replay["new_trials"] == 0 and replay["results"] == third["results"]
    assert not replay["strategy_promotion_authorized"]


def test_no_eligible_parent_stops(tmp_path, monkeypatch):
    rows = data()
    mock_evaluator(monkeypatch, good=False)
    store = LearningStore(tmp_path/"memory.sqlite")
    report = evo.run_parameter_evolution(store, rows, **(opts(rows) | {"max_new_trials": 4}))
    assert report["status"] == "COMPLETE" and report["phase"] == "STOP_NO_ELIGIBLE_PARENT"
    assert report["rejection_summary"]["NO_RETURN_IMPROVEMENT"] == 4
    assert not report["pareto_trial_ids"]


def test_pareto_and_regression():
    def row(key, gain, fold, dd):
        return {"trial_id": key, "review": {"disposition": "FURTHER_RESEARCH_ONLY",
                "return_gain": gain, "worst_fold_gain": fold, "drawdown": dd}}
    assert {r["trial_id"] for r in evo._frontier([row("a", 3, 1, 2), row("b", 2, 2, 1),
                                                row("c", 1, 0, 3)])} == {"a", "b"}
    base = StrategyEvidence("ema", "EMA", 1, 40, 2, "ROBUST_CANDIDATE", (1,1,1))
    bad = StrategyEvidence("ema", "EMA", 3, 40, 3, "ROBUST_CANDIDATE", (0,2,2))
    assert set(evo._review(base, bad, 30)["reasons"]) == {"DRAWDOWN_REGRESSION", "FOLD_REGRESSION"}


def test_corrupt_checkpoint_blocks_resume(tmp_path, monkeypatch):
    rows = data()
    mock_evaluator(monkeypatch)
    store = LearningStore(tmp_path/"memory.sqlite")
    evo.run_parameter_evolution(store, rows, **opts(rows))
    with store._connect() as db:
        db.execute("UPDATE learnings SET source='tampered' WHERE topic=?", (evo.TOPIC,))
    with pytest.raises(ValueError, match="integrity"):
        evo.run_parameter_evolution(store, rows, **opts(rows))


@pytest.mark.parametrize("change", [{"family": "unknown"}, {"max_new_trials": 5}, {"risk_per_trade_pct": 2},
                                    {"data_sha256": "wrong"}])
def test_invalid_scope(tmp_path, change):
    rows = data()
    with pytest.raises(ValueError):
        evo.run_parameter_evolution(LearningStore(tmp_path/"memory.sqlite"), rows, **(opts(rows) | change))


def test_real_runner_through_existing_agent(tmp_path):
    rows = data()
    engine = TitanEvolveEngine(LearningStore(tmp_path/"memory.sqlite"))
    context = EvolutionAgentContext(engine, {"candles": rows, "parameter_evolution": opts(rows) | {"max_new_trials": 1}})
    result = ExperimentationAgent().run(context)
    assert result.status == "RESEARCH_ONLY" and result.artifacts["new_trials"] == 1
    assert len(result.artifacts["results"][0]["candidate"]["fold_returns_pct"]) == 3
    assert engine.get_status()["proposals"] == 0
    assert not result.artifacts["paper_order_authorized"] and not result.artifacts["live_trading_authorized"]
    context.payload["promote_skill"] = {"proposal_id": "test"}
    assert ExperimentationAgent().run(context).status == "PROMOTION_BLOCKED"


@pytest.mark.parametrize("mutation", ["extra_authority", "bool_generation", "bool_scope",
                                     "extra_review", "bad_evidence", "bad_json", "noncanonical"])
def test_rehashed_corrupt_checkpoint_blocks_resume(tmp_path, monkeypatch, mutation):
    import json
    rows = data()
    mock_evaluator(monkeypatch)
    store = LearningStore(tmp_path/"memory.sqlite")
    settings = opts(rows)
    first = evo.run_parameter_evolution(store, rows, **settings)
    trial = first["results"][0]
    identity = trial["trial_id"]
    body = json.loads(store.get_learning(identity).content)
    if mutation == "extra_authority":
        body["paper_order_authorized"] = True
    elif mutation == "bool_generation":
        body["spec"]["generation"] = True
    elif mutation == "bool_scope":
        body["scope"]["options"]["use_indian_statutory_costs"] = 1
    elif mutation == "extra_review":
        body["review"]["live_trading_authorized"] = True
    elif mutation == "bad_evidence":
        body["candidate"].pop("fold_returns_pct")
    content = evo._json(body)
    if mutation == "bad_json":
        content = "{"
    elif mutation == "noncanonical":
        content = json.dumps(body, indent=2)
    with store._connect() as db:
        db.execute("UPDATE learnings SET content=?, source=? WHERE learning_id=?",
                   (content, evo._digest(body), identity))
    with pytest.raises(ValueError, match="checkpoint"):
        evo.run_parameter_evolution(store, rows, **settings)
