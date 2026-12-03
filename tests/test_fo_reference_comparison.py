"""Reference comparison is descriptive, not authenticated acceptance."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.compare_fo_reference import compare, compare_files
from scripts.run_fo_local_intake import run_local_intake
from scripts.build_fo_runner import build

ROOT = Path(__file__).resolve().parents[1]
PINS = dict(replay_sha256="a"*64, reference_sha256="b"*64)


@pytest.fixture
def pair():
    report = run_local_intake(ROOT / "examples/fo_quote_replay", quote_replay="replay.json")
    q = report["quote_replay"]
    ref = {"schema": "titan.fo.closed-reference.v1", "source_document_sha256": "c"*64,
           "session_date": "2026-11-02",
           **{k: q[k] for k in ("underlying", "expiry_date", "strike", "option_type", "lot_size")},
           "buy": {"filled_units": 50, "notional_paise": 27500, "fees_paise": 152},
           "sell": {"filled_units": 50, "notional_paise": 25000, "fees_paise": 387}}
    return report, ref


def test_exact_match_is_not_authenticated(pair):
    r = compare(*pair, **PINS)
    assert r["status"] == "ARITHMETIC_MATCH_ONLY"
    assert r["differences_reference_minus_model"]["closed_net_pnl_paise"] == 0
    for k in ("actual_fills_verified", "broker_costs_reconciled", "source_authenticated",
              "actual_market_data_verified", "production_ready", "paper_order_authorized",
              "live_trading_authorized", "strategy_performance_verified"):
        assert r[k] is False
    assert r["broker_orders_transmitted"] == 0


@pytest.mark.parametrize("side,field,delta,pnl_delta", [
    ("buy", "fees_paise", 1, -1), ("sell", "fees_paise", 1, -1),
    ("buy", "notional_paise", 10, -10), ("sell", "notional_paise", 10, 10)])
def test_reference_difference(pair, side, field, delta, pnl_delta):
    report, ref = pair
    ref[side][field] += delta
    r = compare(report, ref, **PINS)
    assert r["status"] == "REFERENCE_DIFFERENCES"
    assert r["differences_reference_minus_model"][side][field] == delta
    assert r["differences_reference_minus_model"]["closed_net_pnl_paise"] == pnl_delta


def test_offsetting_differences_never_match(pair):
    report, ref = pair
    ref["buy"]["notional_paise"] += 10
    ref["sell"]["notional_paise"] += 10
    r = compare(report, ref, **PINS)
    assert r["status"] == "REFERENCE_DIFFERENCES"
    assert r["differences_reference_minus_model"]["closed_net_pnl_paise"] == 0


@pytest.mark.parametrize("key,value", [
    ("underlying", "BANKNIFTY"), ("option_type", "PE"), ("strike", 105),
    ("session_date", "2026-11-03"), ("lot_size", True),
    ("source_document_sha256", "a"*64), ("source_document_sha256", "invalid")])
def test_wrong_reference_identity_blocks(pair, key, value):
    report, ref = pair
    ref[key] = value
    with pytest.raises(ValueError):
        compare(report, ref, **PINS)


@pytest.mark.parametrize("field,value", [
    ("filled_units", 49), ("filled_units", True), ("fees_paise", -1),
    ("notional_paise", 0), ("fees_paise", 1.0)])
def test_invalid_reference_economics(pair, field, value):
    report, ref = pair
    ref["buy"][field] = value
    with pytest.raises(ValueError):
        compare(report, ref, **PINS)


@pytest.mark.parametrize("field,value", [
    ("live_trading_authorized", True), ("broker_orders_transmitted", False),
    ("ending_cash_paise", 996962), ("closed_trade_net_pnl_paise", -3038),
    ("remaining_units", 25), ("status", "OPEN_POSITION")])
def test_invalid_model_blocks(pair, field, value):
    report, ref = pair
    report["quote_replay"][field] = value
    with pytest.raises(ValueError):
        compare(report, ref, **PINS)


def write(path, obj):
    raw = json.dumps(obj, allow_nan=False).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_pinned_files_and_portable_cli(pair, tmp_path):
    rp, fp = tmp_path / "report.json", tmp_path / "reference.json"
    pins = dict(replay_sha256=write(rp, pair[0]), reference_sha256=write(fp, pair[1]))
    assert compare_files(rp, fp, **pins)["status"] == "ARITHMETIC_MATCH_ONLY"
    app = tmp_path / "runner.pyz"
    build(app)
    command = [sys.executable, "-I", "-S", str(app), "compare-reference",
               "--replay", str(rp), "--reference", str(fp), "--replay-sha256",
               pins["replay_sha256"], "--reference-sha256", pins["reference_sha256"]]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and json.loads(result.stdout)["status"] == "ARITHMETIC_MATCH_ONLY"
    fp.write_bytes(fp.read_bytes()+b" ")
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "BLOCKED"
    assert str(fp) not in result.stdout


def test_duplicate_key_blocks_even_if_pinned(pair, tmp_path):
    rp, fp = tmp_path / "report.json", tmp_path / "reference.json"
    pins = dict(replay_sha256=write(rp, pair[0]))
    raw = json.dumps(pair[1]).replace('"schema":', '"schema":"wrong","schema":', 1).encode()
    fp.write_bytes(raw)
    pins["reference_sha256"] = hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        compare_files(rp, fp, **pins)
