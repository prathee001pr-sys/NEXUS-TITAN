"""Offline campaign tests, including real existing backtest integration."""
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.agents import EvolutionAgentContext, ExperimentationAgent
from nexus_titan.self_improvement import research_campaign as campaign
from nexus_titan.self_improvement.experimentation import StrategyComparison, StrategyEvidence


def candles():
    start = datetime(2025, 1, 1, 4, tzinfo=timezone.utc)
    return [dict(timestamp=(start+timedelta(minutes=i)).isoformat(),
                 open=100.0+i%20, high=102.0+i%20, low=98.0+i%20,
                 close=100.0+i%20, volume=1000.0) for i in range(180)]


def args(data):
    return dict(data_sha256=campaign.campaign_data_sha256(data),
                contract_id="SYNTHETIC-NIFTY-OPT", instrument_type="OPTIONS",
                baseline_key="sma", instrument_lot_size=25, starting_capital=100000,
                stop_loss_pct=2, max_new_trials=2)


def fake_runner(monkeypatch):
    calls = []
    def compare(self, data, baseline, key, **options):
        calls.append(key)
        base = StrategyEvidence(baseline, baseline, 1.0, 40, 2.0, "ROBUST_CANDIDATE",
                                (1., 1., 1.), "INDIAN_STATUTORY", options["instrument_type"])
        cand = StrategyEvidence(key, key, 3.0, 40, 2.0, "ROBUST_CANDIDATE",
                                (2., 2., 2.) if key == "ema" else (0., 2., 3.),
                                "INDIAN_STATUTORY", options["instrument_type"])
        return StrategyComparison(base, cand, 40, True, ())
    monkeypatch.setattr(campaign.StrategyExperimentRunner, "compare", compare)
    return calls


def test_resume_and_negative_evidence(tmp_path, monkeypatch):
    data = candles()
    opts = args(data)
    calls = fake_runner(monkeypatch)
    path = tmp_path / "memory.sqlite"
    store = LearningStore(path)
    first = campaign.run_research_campaign(store, data, **opts)
    assert first["new_trials"] == 2 and first["research_shortlist"] == ["ema"]
    assert first["results"][1]["review"]["status"] == "REJECTED_OR_INSUFFICIENT"
    assert not first["strategy_promotion_authorized"]
    second = campaign.run_research_campaign(LearningStore(path), data, **opts)
    assert second["reused_trials"] == 2 and second["new_trials"] == 2
    assert second["campaign_id"] == first["campaign_id"]
    assert len(set(calls)) == len(calls) == 4
    third = campaign.run_research_campaign(store, data, **(opts | {"max_new_trials": 4}))
    assert third["status"] == "COMPLETE" and third["new_trials"] == 3
    replay = campaign.run_research_campaign(store, data, **opts)
    assert replay["new_trials"] == 0 and replay["reused_trials"] == 7
    assert len(store.list_learnings(topic=campaign.TOPIC)) == 7
    assert TitanEvolveEngine(store).get_status()["proposals"] == 0


def test_scope_change_and_pin(tmp_path, monkeypatch):
    data = candles()
    opts = args(data)
    fake_runner(monkeypatch)
    store = LearningStore(tmp_path/"memory.sqlite")
    first = campaign.run_research_campaign(store, data, **opts)
    changed = campaign.run_research_campaign(store, data, **(opts | {"fee_per_side": 30}))
    assert changed["campaign_id"] != first["campaign_id"] and changed["reused_trials"] == 0
    data[0]["volume"] += 1
    with pytest.raises(ValueError, match="digest"):
        campaign.run_research_campaign(store, data, **opts)


def test_checkpoint_tamper_blocks_before_new_trials(tmp_path, monkeypatch):
    data = candles()
    opts = args(data)
    calls = fake_runner(monkeypatch)
    store = LearningStore(tmp_path/"memory.sqlite")
    campaign.run_research_campaign(store, data, **opts)
    with store._connect() as db:
        db.execute("UPDATE learnings SET source='wrong' WHERE topic=?", (campaign.TOPIC,))
    with pytest.raises(ValueError, match="integrity"):
        campaign.run_research_campaign(store, data, **opts)
    assert len(calls) == 2


@pytest.mark.parametrize("change", [{"max_new_trials": 5}, {"risk_per_trade_pct": True},
    {"instrument_type": "EQUITY_DELIVERY"}, {"instrument_lot_size": 0}])
def test_reject_bad_campaign_scope(tmp_path, change):
    data = candles()
    with pytest.raises(ValueError):
        campaign.run_research_campaign(LearningStore(tmp_path/"memory.sqlite"), data, **(args(data) | change))


def test_reject_nonchronological_and_normalize_timezone():
    data = candles()
    pin = campaign.campaign_data_sha256(data)
    for row in data:
        row["timestamp"] = datetime.fromisoformat(row["timestamp"]).astimezone(campaign.IST).isoformat()
    assert campaign.campaign_data_sha256(data) == pin
    data[1]["timestamp"] = data[0]["timestamp"]
    with pytest.raises(ValueError, match="chronological"):
        campaign.campaign_data_sha256(data)


def test_actual_runner_and_agent_integration(tmp_path):
    data = candles()
    opts = args(data) | {"max_new_trials": 1}
    engine = TitanEvolveEngine(LearningStore(tmp_path/"memory.sqlite"))
    context = EvolutionAgentContext(engine, {"candles": data, "research_campaign": opts})
    result = ExperimentationAgent().run(context)
    assert result.status == "RESEARCH_ONLY"
    report = result.artifacts
    assert report["new_trials"] == 1
    assert len(report["results"][0]["candidate"]["fold_returns_pct"]) == 3
    assert not report["live_trading_authorized"] and not report["paper_order_authorized"]
    assert engine.get_status()["proposals"] == 0
    assert ExperimentationAgent().run(context).artifacts["new_trials"] == 1
    context.payload["promote_skill"] = {"proposal_id": "test"}
    assert ExperimentationAgent().run(context).status == "PROMOTION_BLOCKED"


def test_offline_campaign_cli_checkpoints_and_resumes_real_evaluator(tmp_path):
    data = candles()
    csv_path = tmp_path / "candles.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=data[0])
        writer.writeheader()
        writer.writerows(data)
    plan = tmp_path / "plan.json"
    settings = args(data) | {"max_new_trials": 1}
    plan.write_text(json.dumps({"research_campaign": settings}), encoding="utf-8")
    script = Path(__file__).resolve().parents[1] / "scripts" / "run_evolve_agents.py"
    command = [sys.executable, str(script), "--csv", str(csv_path), "--fo-research-plan",
               str(plan), "--db", str(tmp_path / "memory.sqlite")]
    receipts = []
    for _ in range(2):
        completed = subprocess.run(command, capture_output=True, text=True, check=True, timeout=30)
        report = json.loads(completed.stdout)
        (experiment,) = [r for r in report["agent_results"] if r["agent_id"] == "EXPERIMENTATION"]
        assert experiment["status"] == "RESEARCH_ONLY"
        assert report["agent_count"] == 12
        assert report["storage"]["proposals"] == 0
        receipts.append(experiment["artifacts"])
    assert receipts[1]["campaign_id"] == receipts[0]["campaign_id"]
    assert receipts[1]["reused_trials"] == 1
    assert receipts[1]["results"][0] == receipts[0]["results"][0]
    assert receipts[1]["live_trading_authorized"] is False

    plan.write_text('{"research_campaign": {}, "research_campaign": {}}', encoding="utf-8")
    rejected = subprocess.run(command, capture_output=True, text=True, timeout=10)
    assert rejected.returncode == 2
    assert "Duplicate key" in rejected.stderr


@pytest.mark.parametrize("relative", ["risk/portfolio_risk.py", "risk/authoritative_risk.py"])
def test_risk_dependency_change_invalidates_evaluator_pin(monkeypatch, relative):
    root = Path(campaign.__file__).resolve().parent.parent
    original_read = Path.read_bytes
    before = campaign._evaluator_fingerprint()
    def changed_read(path):
        value = original_read(path)
        return value + b"\n# hypothetical changed risk implementation" if path == root / relative else value
    monkeypatch.setattr(Path, "read_bytes", changed_read)
    assert campaign._evaluator_fingerprint() != before
