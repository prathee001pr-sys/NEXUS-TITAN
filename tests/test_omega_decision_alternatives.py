"""Synthetic counterfactual CLI, memory and restart acceptance."""
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from nexus_titan.self_improvement.agents import EvolutionAgentContext, ExperimentationAgent, LearningMemoryAgent
from nexus_titan.self_improvement.decision_alternatives import decision_source_lineage, review_decision_alternatives
from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.research_campaign import campaign_data_sha256


def inputs():
    start = datetime(2026, 10, 5, 4, tzinfo=timezone.utc)
    bars = []
    for i in range(120):
        price = 100 + i % 9
        bars.append(dict(timestamp=(start + timedelta(minutes=i)).isoformat(), open=price,
                         high=price+1, low=price-1, close=price, volume=1000))
    settings = dict(data_sha256=campaign_data_sha256(bars), contract_id="NIFTY-TEST",
                    instrument_type="FUTURES", decision_index=20, horizon_bars=5,
                    starting_capital=100000, instrument_lot_size=5, stop_loss_pct=2,
                    dataset_class="SYNTHETIC_SMOKE_FIXTURE")
    return bars, settings


def test_counterfactual_source_alias_restart_and_memory(tmp_path):
    bars, settings = inputs()
    db = tmp_path / "research.sqlite"
    store = LearningStore(db)
    engine = TitanEvolveEngine(store)
    agent = ExperimentationAgent()
    review = agent.run(EvolutionAgentContext(engine, {"decision_alternatives":settings, "candles":bars}))
    assert review.status == "RESEARCH_ONLY"
    first = review.artifacts
    assert first["added"] and first["alternatives"]["ABSTAIN"]["net_pnl"] == 0
    assert first["alternatives"]["LONG"]["fees"] > 0 and "SHORT" in first["alternatives"]
    subset = bars[4:]
    second = review_decision_alternatives(LearningStore(db), subset, **(settings | {
        "decision_index":16, "data_sha256":campaign_data_sha256(subset)}))
    assert not second["added"] and second["source_added"] and second["record_id"] == first["record_id"]
    assert len(store.list_learnings(topic="fo-decision-alternatives")) == 1
    source = second["source_id"]
    ctx = EvolutionAgentContext(engine, {"memory_lineage_id":source})
    graph = LearningMemoryAgent().run(ctx).artifacts["research_lineage"]
    assert graph["source"]["window_sha256"] == graph["review"]["scope"]["window_sha256"]
    assert graph["independent_evidence_count"] == 0
    assert not graph["review"]["paper_order_authorized"]
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE learnings SET content='{}' WHERE learning_id=?", (first["record_id"],))
    with pytest.raises(ValueError,match="changed"):
        decision_source_lineage(store, source)


def test_offline_cli_replays_costed_options_and_loads_one_review(tmp_path):
    bars, settings = inputs()
    settings["instrument_type"] = "OPTIONS"
    csv_path = tmp_path/"source.csv"
    with csv_path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=bars[0])
        writer.writeheader()
        writer.writerows(bars)
    plan = tmp_path/"plan.json"
    plan.write_text(json.dumps({"decision_alternatives":settings}))
    db = tmp_path/"qa.sqlite"
    command = [sys.executable, str(Path(__file__).resolve().parents[1]/"scripts/run_evolve_agents.py"), "--db", str(db)]
    def call(*args):
        return json.loads(subprocess.check_output([*command,*map(str,args)], text=True, timeout=30))
    report = call("--csv", csv_path, "--fo-research-plan", plan)
    receipt = next(x for x in report["agent_results"] if x["agent_id"] == "EXPERIMENTATION")["artifacts"]
    assert set(receipt["alternatives"]) == {"LONG","ABSTAIN"}
    replay = call("--decision-source-id", receipt["source_id"])
    assert replay["provider_requests"] == 0 and not replay["agent_cycle_executed"]
    assert replay["result"]["record_id"] == receipt["record_id"]


def test_concurrent_review_deduplicates_and_changed_future_retains_one_review(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    bars, settings = inputs()
    db = tmp_path/"case.sqlite"
    store = LearningStore(db)
    with ThreadPoolExecutor(2) as pool:
        receipts = list(pool.map(lambda _: review_decision_alternatives(store, bars, **settings), range(2)))
    assert sum(r["added"] for r in receipts) == sum(r["source_added"] for r in receipts) == 1
    changed = bars[:-1] + [dict(bars[-1], high=999)]
    third = review_decision_alternatives(store, changed, **(settings | {"data_sha256":campaign_data_sha256(changed)}))
    assert not third["added"] and third["source_added"]
    assert third["alternatives"] == receipts[0]["alternatives"]
    bad = EvolutionAgentContext(TitanEvolveEngine(store), {"decision_alternatives":settings, "candles":bars,
                                                            "promote_skill":{"proposal_id":"x"}})
    assert ExperimentationAgent().run(bad).status == "PROMOTION_BLOCKED"


@pytest.mark.parametrize("initial", [None, b"", b"invalid sqlite data"])
def test_archive_lookup_preserves_missing_empty_and_invalid_inputs(tmp_path, initial):
    db = tmp_path / "archive.sqlite"
    if initial is not None:
        db.write_bytes(initial)
    command = [sys.executable, str(Path(__file__).resolve().parents[1] / "scripts/run_evolve_agents.py"),
               "--db", str(db), "--decision-source-id", "fo-decision-source:" + "0" * 64]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.strip() == "Archived decision review unavailable or inconsistent."
    assert (db.read_bytes() if db.exists() else None) == initial


def test_archived_review_sees_committed_wal_and_denies_writes(tmp_path):
    db = tmp_path / "research #1?.sqlite"
    writer = LearningStore(db)
    bars, settings = inputs()
    with writer._connect() as active:
        active.execute("BEGIN")
        active.execute("SELECT COUNT(*) FROM learnings").fetchone()
        receipt = review_decision_alternatives(writer, bars, **settings)
        archive = LearningStore(db, read_only=True)
        lineage = decision_source_lineage(archive, receipt["source_id"])
        assert lineage["record_id"] == receipt["record_id"]
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            TitanEvolveEngine(archive).learn("test", "test", "fixture", "test", 0.0)
