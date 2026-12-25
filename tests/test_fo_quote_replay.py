"""Operator replay against fabricated futures, option quotes and displayed quantities."""
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts import run_fo_local_intake as intake

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "fo_quote_replay"


def read(path):
    return json.loads(path.read_bytes())


def write(path, document):
    path.write_text(json.dumps(document, allow_nan=False), encoding="utf-8")


@pytest.fixture
def dataset(tmp_path):
    return shutil.copytree(EXAMPLE, tmp_path / "case")


def store_inputs(root, plan, depth):
    write(root / "depth.json", depth)
    plan["depth_sha256"] = hashlib.sha256((root / "depth.json").read_bytes()).hexdigest()
    write(root / "replay.json", plan)


def replay(root):
    return intake.run_local_intake(root, quote_replay="replay.json")["quote_replay"]


@pytest.mark.parametrize("market,kind", [
    ("NIFTY", "CE"), ("NIFTY", "PE"), ("BANKNIFTY", "CE"), ("BANKNIFTY", "PE"),
], ids=("nifty-call", "nifty-put", "banknifty-call", "banknifty-put"))
def test_quote_replay_from_files_with_fees(dataset, market, kind):
    # Adapt the entire quoted contract, including the actual CSV hashes, for each case.
    for directory, manifest_name in (("future", "future.json"), ("options", "options.json")):
        manifest = read(dataset / manifest_name)
        contract = manifest["contract"]
        contract["symbol"] = contract["symbol"].replace("NIFTY", market)
        contract["underlying"] = market
        for file in (dataset / directory).glob("*.csv"):
            file.write_bytes(file.read_bytes().replace(b"NIFTY", market.encode()))
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            if directory == "future":
                manifest["declaration"]["expected_sha256"] = digest
            else:
                manifest["underlying"] = market
                next(s for s in manifest["snapshots"] if s["filename"] == file.name)["sha256"] = digest
        write(dataset / manifest_name, manifest)
    plan, depth = read(dataset / "replay.json"), read(dataset / "depth.json")
    plan["option_type"] = depth["option_type"] = kind
    depth.update(underlying=market, symbol=market + "OPT")
    for row, snap in zip(depth["observations"], read(dataset / "options.json")["snapshots"], strict=True):
        row["snapshot_sha256"] = snap["sha256"]
    store_inputs(dataset, plan, depth)
    original = {p: p.read_bytes() for p in dataset.rglob("*") if p.is_file()}
    result = replay(dataset)
    assert result == replay(dataset)
    assert result["status"] == "POSITION_CLOSED"
    assert (result["underlying"], result["option_type"]) == (market, kind)
    assert (result["entry"]["notional_paise"], result["exit"]["notional_paise"]) == (27500, 25000)
    assert (result["entry"]["fees_paise"], result["exit"]["fees_paise"]) == (152, 387)
    assert result["estimated_fees_paise"] == 539
    assert result["ending_cash_paise"] == 996961
    assert result["realized_net_pnl_paise"] == result["closed_trade_net_pnl_paise"] == -3039
    assert result["remaining_units"] == result["remaining_cost_basis_paise"] == 0
    assert original == {p: p.read_bytes() for p in dataset.rglob("*") if p.is_file()}
    assert all(result[key] is False for key in ("market_depth_authenticated", "broker_costs_reconciled",
               "actual_fills_verified", "strategy_performance_verified", "paper_order_authorized", "live_trading_authorized"))
    assert result["broker_orders_transmitted"] == 0


@pytest.mark.parametrize("entry_depth,exit_depth,bought,sold,status", [
    (0, 500, 0, 0, "NO_ENTRY_FILL"), (99, 500, 0, 0, "NO_ENTRY_FILL"),
    (100, 500, 25, 25, "POSITION_CLOSED"), (500, 0, 50, 0, "OPEN_POSITION"),
    (500, 100, 50, 25, "OPEN_POSITION"),
], ids=("zero-entry", "below-one-lot", "partial-buy", "zero-exit", "partial-exit"))
def test_displayed_depth_controls_inventory_and_realized_cost_basis(dataset, entry_depth, exit_depth, bought, sold, status):
    plan, depth = read(dataset / "replay.json"), read(dataset / "depth.json")
    depth["observations"][0]["ask_quantity"] = entry_depth
    depth["observations"][1]["bid_quantity"] = exit_depth
    store_inputs(dataset, plan, depth)
    r = replay(dataset)
    assert r["status"] == status and r["entry"]["filled_units"] == bought
    assert r["remaining_units"] == bought - sold
    if bought:
        assert r["exit"]["requested_units"] == bought and r["exit"]["filled_units"] == sold
        cost = r["entry"]["notional_paise"] + r["entry"]["fees_paise"]
        assert r["remaining_cost_basis_paise"] == cost - cost * sold // bought
    else:
        assert r["exit"] is None and r["estimated_fees_paise"] == 0
    assert (r["closed_trade_net_pnl_paise"] is None) == (not bought or bought != sold)
    assert (r["realized_net_pnl_paise"] is None) == (sold == 0)
    assert r["ending_cash_paise"] + r["remaining_cost_basis_paise"] == r["starting_cash_paise"] + (r["realized_net_pnl_paise"] or 0)


@pytest.mark.parametrize("container,key,value,reason", [
    ("plan", "entry_at", "2026-11-02T09:17:00+05:30", "REPLAY_OBSERVATION_ORDER"),
    ("plan", "exit_at", "2026-11-02T09:20:00+05:30", "REPLAY_OBSERVATION_MISSING"),
    ("plan", "exit_at", "2026-11-03T09:17:00+05:30", "REPLAY_OBSERVATION_ORDER"),
    ("plan", "entry_at", "2026-11-02T09:16:00", "REPLAY_MANIFEST"),
    ("plan", "dataset_id", "another-expiry", "REPLAY_DATASET"),
    ("plan", "starting_cash_paise", True, "REPLAY_PLAN"),
    ("plan", "starting_cash_paise", 27651, "REPLAY_ACCOUNT_RECONCILIATION"),
    ("plan", "lots", 100, "REPLAY_FILL_INPUT"),
    ("depth", "dataset_id", "other", "REPLAY_DEPTH_INSTRUMENT"),
    ("depth", "option_type", "PE", "REPLAY_DEPTH_INSTRUMENT"),
    ("depth", "expiry_date", "2026-11-12", "REPLAY_DEPTH_INSTRUMENT"),
    ("depth", "strike", 150, "REPLAY_DEPTH_INSTRUMENT"),
    ("depth", "source_declared_verified", 1, "REPLAY_DEPTH_EVIDENCE"),
    ("depth", "observations", [], "REPLAY_DEPTH_EVIDENCE"),
    ("book", "snapshot_sha256", "0" * 64, "REPLAY_QUOTE_TIME_OR_HASH"),
    ("book", "as_of", "2026-11-02T09:16:01+05:30", "REPLAY_QUOTE_TIME_OR_HASH"),
    ("book", "ask_price", 6, "REPLAY_DEPTH_PRICE_LEVEL"),
    ("book", "bid_quantity", True, "REPLAY_DEPTH_QUANTITY"),
    ("book", "ask_quantity", -1, "REPLAY_DEPTH_QUANTITY"),
    ("cost", "effective_from", "2026-11-03", "REPLAY_COST_SCHEDULE"),
    ("cost", "effective_to", "2026-11-01", "REPLAY_COST_SCHEDULE"),
    ("cost", "source_reference", "", "REPLAY_COST_SCHEDULE"),
    ("cost", "brokerage_pct", True, "REPLAY_COST_SCHEDULE"),
    ("cost", "gst_pct", -1, "REPLAY_COST_SCHEDULE"),
])
def test_bad_replay_input_blocks_whole_report(dataset, container, key, value, reason):
    plan, depth = read(dataset / "replay.json"), read(dataset / "depth.json")
    selected = {"plan": plan, "depth": depth, "book": depth["observations"][0], "cost": plan["cost_schedule"]}
    selected[container][key] = value
    store_inputs(dataset, plan, depth)
    with pytest.raises(intake.QuoteReplayError, match=reason):
        replay(dataset)


def test_fully_invested_entry_can_exit(dataset):
    plan = read(dataset / "replay.json")
    plan["starting_cash_paise"] = 27652
    write(dataset / "replay.json", plan)
    r = replay(dataset)
    assert r["entry"]["cash_after_paise"] == 0 and r["ending_cash_paise"] == 24613


def test_unfilled_case_still_requires_valid_fees(dataset):
    plan, depth = read(dataset / "replay.json"), read(dataset / "depth.json")
    depth["observations"][0]["ask_quantity"] = 0
    del plan["cost_schedule"]["gst_pct"]
    store_inputs(dataset, plan, depth)
    with pytest.raises(intake.QuoteReplayError, match="REPLAY_COST_SCHEDULE"):
        replay(dataset)


@pytest.mark.parametrize("file", ["depth.json", "replay.json"])
def test_mid_replay_source_change_blocks(dataset, monkeypatch, file):
    original = intake.replay_local_option_quotes
    def mutate(*args, **kwargs):
        result = original(*args, **kwargs)
        path = dataset / file
        path.write_bytes(path.read_bytes() + b" ")
        return result
    monkeypatch.setattr(intake, "replay_local_option_quotes", mutate)
    with pytest.raises(intake.QuoteReplayError, match="REPLAY_SOURCE_CHANGED"):
        replay(dataset)


def test_example_cli_and_missing_depth_are_actionable(dataset):
    args = [sys.executable, str(ROOT / "scripts/run_fo_local_intake.py"), "--root", str(dataset)]
    plain = subprocess.run(args, capture_output=True, text=True, check=True, timeout=30)
    assert "quote_replay" not in json.loads(plain.stdout)
    args += ["--quote-replay", "replay.json"]
    ok = subprocess.run(args, capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(ok.stdout)["quote_replay"]["closed_trade_net_pnl_paise"] == -3039
    file = dataset / "depth.json"
    file.write_bytes(file.read_bytes() + b" ")
    invalid = subprocess.run(args, capture_output=True, text=True, timeout=30)
    assert invalid.returncode == 2 and json.loads(invalid.stdout)["block_reason"] == "REPLAY_DEPTH_DIGEST"
    file.unlink()
    missing = subprocess.run(args, capture_output=True, text=True, timeout=30)
    r = json.loads(missing.stdout)
    assert missing.returncode == 2 and r["block_reason"] == "REPLAY_INPUT_FILES"
    assert "quote_replay" not in r and r["broker_orders_transmitted"] == 0
    assert str(dataset) not in missing.stdout


def change_snapshot(dataset, depth, *, number, replacements):
    manifest = read(dataset / "options.json")
    declaration = manifest["snapshots"][number]
    path = dataset / "options" / declaration["filename"]
    body = path.read_text()
    for old, new in replacements:
        assert old in body
        body = body.replace(old, new)
    path.write_text(body)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    declaration["sha256"] = depth["observations"][number]["snapshot_sha256"] = sha
    write(dataset / "options.json", manifest)


def test_profitable_scenario_and_equivalent_utc_instants(dataset):
    plan, depth = read(dataset / "replay.json"), read(dataset / "depth.json")
    change_snapshot(dataset, depth, number=1, replacements=[(",5.00,5.50,5.25,", ",7.00,7.50,7.25,")])
    depth["observations"][1].update(bid_price=7.0, ask_price=7.5)
    plan["exit_at"] = "2026-11-02T03:47:00Z"
    store_inputs(dataset, plan, depth)
    report = replay(dataset)
    assert report["exit"]["notional_paise"] == 35000
    assert report["realized_net_pnl_paise"] == 7500 - report["estimated_fees_paise"] > 0
    assert report["ending_cash_paise"] - report["starting_cash_paise"] == report["closed_trade_net_pnl_paise"]


def test_futures_evidence_cannot_postdate_quote_even_if_snapshot_arrives_later(dataset):
    plan, depth = read(dataset / "replay.json"), read(dataset / "depth.json")
    first = depth["observations"][0]
    earlier = (datetime.fromisoformat(first["as_of"]) - timedelta(milliseconds=1)).isoformat()
    change_snapshot(dataset, depth, number=0, replacements=[(first["as_of"], earlier)])
    first["as_of"] = earlier
    store_inputs(dataset, plan, depth)
    assert intake.run_local_intake(dataset)["aligned_observations"] == 2
    with pytest.raises(intake.QuoteReplayError, match="REPLAY_QUOTE_TIME_OR_HASH"):
        replay(dataset)


@pytest.mark.parametrize("mismatch", ["future", "stale"])
def test_depth_clock_rejected_with_unchanged_quote(dataset, mismatch):
    plan, depth = read(dataset / "replay.json"), read(dataset / "depth.json")
    book = depth["observations"][1]
    observed = datetime.fromisoformat(book["as_of"])
    book["as_of"] = (observed + timedelta(seconds=1 if mismatch == "future" else -3)).isoformat()
    store_inputs(dataset, plan, depth)
    with pytest.raises(intake.QuoteReplayError, match="REPLAY_QUOTE_TIME_OR_HASH"):
        replay(dataset)


def test_duplicate_and_overflow_numbers_in_private_manifest_are_rejected(dataset):
    path = dataset / "depth.json"
    initial = path.read_text()
    for bad in (initial.replace('"strike": 100', '"strike": 1e999'),
                initial.replace('"strike": 100', '"strike": 101, "strike": 100')):
        path.write_text(bad)
        with pytest.raises(intake.QuoteReplayError, match="REPLAY_INPUT_FILES"):
            replay(dataset)
