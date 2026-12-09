from datetime import datetime, timedelta, timezone
import pytest
from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.agents import EvolutionAgentContext, ExperimentationAgent
from nexus_titan.self_improvement import parameter_evolution as evo
from nexus_titan.self_improvement.experimentation import StrategyEvidence
from nexus_titan.self_improvement.research_campaign import campaign_data_sha256
from nexus_titan.self_improvement.strategy_discovery import run_strategy_discovery


def rows():
    start = datetime(2025, 1, 1, 4, tzinfo=timezone.utc)
    return [dict(timestamp=(start+timedelta(minutes=i)).isoformat(), open=100+i%20,
                 high=102+i%20, low=98+i%20, close=100+i%20, volume=1000) for i in range(180)]


def settings(data):
    return dict(data_sha256=campaign_data_sha256(data), contract_id="SYNTHETIC-FO",
                instrument_type="OPTIONS", instrument_lot_size=25, starting_capital=100000,
                stop_loss_pct=2, families=["rsi", "ema"])


def stub(monkeypatch, good=True):
    calls = []
    def evaluate(family, params, data, options):
        calls.append((family, dict(params)))
        score = 1.0 if params == evo._default(family) else (2.0 if good else -1.0)
        return StrategyEvidence(family, family, score, 40, 2.0, "ROBUST_CANDIDATE",
                                (score,)*3, "INDIAN_STATUTORY", options["instrument_type"])
    monkeypatch.setattr(evo, "_evaluate", evaluate)
    return calls


def test_fair_progress_resume(tmp_path, monkeypatch):
    data = rows(); opts = settings(data); path = tmp_path/"memory.db"
    calls = stub(monkeypatch)
    first = run_strategy_discovery(LearningStore(path), data, **opts)
    assert first["family_order"] == ["ema", "rsi"]
    assert first["new_trials"] == 2 and first["status"] == "PARTIAL"
    assert first["research_candidates"] == []
    assert [r["new_trials"] for r in first["family_reports"]] == [1, 1]
    for _ in range(10):
        final = run_strategy_discovery(LearningStore(path), data, **(opts | {"max_new_trials_per_family": 2}))
        assert final["campaign_id"] == first["campaign_id"]
        assert final["new_trials"] <= 4
        if final["status"] == "COMPLETE": break
    assert final["status"] == "COMPLETE" and final["families_complete"] == 2
    assert {r["family"] for r in final["research_candidates"]} == {"ema", "rsi"}
    count = len(calls)
    replay = run_strategy_discovery(LearningStore(path), data, **(opts | {"families": ["ema", "rsi"]}))
    assert replay["new_trials"] == 0 and len(calls) == count
    assert replay["research_candidates"] == final["research_candidates"]
    for flag in ("independent_test_verified", "strategy_promotion_authorized", "paper_order_authorized", "live_trading_authorized"):
        assert replay[flag] is False
    assert replay["broker_orders_transmitted"] == 0


def test_all_families_bounded(tmp_path, monkeypatch):
    data = rows(); calls = stub(monkeypatch)
    report = run_strategy_discovery(LearningStore(tmp_path/"memory.db"), data, **(settings(data) | {"families": None}))
    assert report["new_trials"] == 8 and len(calls) == 16
    assert len(report["family_reports"]) == 8


@pytest.mark.parametrize("override", [{"families": []}, {"families": ["ema", "ema"]},
    {"families": ["ema", "unknown"]}, {"families": ["ema", {}]}, {"families": "ema"},
    {"max_new_trials_per_family": True}, {"max_new_trials_per_family": 0},
    {"families": None, "max_new_trials_per_family": 2}, {"data_sha256": "invalid"},
    {"risk_per_trade_pct": 2}, {"instrument_lot_size": True}])
def test_invalid_settings(tmp_path, monkeypatch, override):
    data = rows(); calls = stub(monkeypatch)
    with pytest.raises(ValueError):
        run_strategy_discovery(LearningStore(tmp_path/"memory.db"), data, **(settings(data) | override))
    assert not calls


def test_no_eligible_candidates(tmp_path, monkeypatch):
    data = rows(); stub(monkeypatch, False)
    report = run_strategy_discovery(LearningStore(tmp_path/"memory.db"), data,
                                    **(settings(data) | {"max_new_trials_per_family": 4}))
    assert report["status"] == "COMPLETE" and report["disposition"] == "NO_ELIGIBLE_CANDIDATE"
    assert report["research_candidates"] == []


def test_real_agent_and_isolation(tmp_path):
    data = rows(); engine = TitanEvolveEngine(LearningStore(tmp_path/"memory.db"))
    ctx = EvolutionAgentContext(engine, {"candles": data, "strategy_discovery": settings(data)})
    result = ExperimentationAgent().run(ctx)
    assert result.status == "RESEARCH_ONLY" and result.artifacts["new_trials"] == 2
    assert all(len(r["results"][0]["candidate"]["fold_returns_pct"]) == 3 for r in result.artifacts["family_reports"])
    assert engine.get_status()["proposals"] == 0
    ctx.payload["promote_skill"] = {"proposal_id": "test"}
    assert ExperimentationAgent().run(ctx).status == "PROMOTION_BLOCKED"
