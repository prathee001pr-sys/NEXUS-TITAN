"""Compare a pinned closed option replay with a separate reference transcription.

Arithmetic only, never authenticated broker evidence or execution permission.
"""
from __future__ import annotations

import argparse
from datetime import timedelta, timezone
from decimal import Decimal
import hmac
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from nexus_titan.data.fo_manifest import aware_time, iso_date, read_manifest, require_fields

IST = timezone(timedelta(hours=5, minutes=30))
SHA = re.compile(r"[0-9a-f]{64}")
METRICS = ("filled_units", "notional_paise", "fees_paise")
IDENTITY = ("underlying", "expiry_date", "option_type", "strike", "lot_size", "session_date")


def _sha(value):
    if type(value) is not str or SHA.fullmatch(value) is None:
        raise ValueError("digest required")
    return value


def _number(value, *, positive=False):
    if type(value) is not int or not 0 <= value <= 10**15 or (positive and not value):
        raise ValueError("bounded integer required")
    return value


def _identity(obj):
    market, kind = obj["underlying"], obj["option_type"]
    expiry, session = iso_date(obj["expiry_date"]), iso_date(obj["session_date"])
    strike = obj["strike"]
    if (market not in ("NIFTY", "BANKNIFTY") or kind not in ("CE", "PE")
            or type(strike) not in (int, float) or not 0 < strike <= 10**9 or session > expiry):
        raise ValueError("invalid contract identity")
    return market, expiry, kind, Decimal(str(strike)), _number(obj["lot_size"], positive=True), session


def _leg(obj, lot, *, reference=False):
    if reference:
        require_fields(obj, METRICS)
    if type(obj) is not dict:
        raise ValueError("leg required")
    units, notional, fees = (_number(obj[k], positive=k != "fees_paise") for k in METRICS)
    if units % lot:
        raise ValueError("whole lots required")
    return units, notional, fees


def _pnl(buy, sell):
    if buy[0] != sell[0]:
        raise ValueError("closed flat position required")
    return sell[1] - sell[2] - buy[1] - buy[2]


def _scope():
    return {
        "schema": "titan.fo.reference-comparison.v1",
        "source_authenticated": False, "broker_costs_reconciled": False,
        "actual_fills_verified": False, "actual_market_data_verified": False,
        "strategy_performance_verified": False, "paper_order_authorized": False,
        "live_trading_authorized": False, "production_ready": False,
        "broker_orders_transmitted": 0,
    }


def compare(replay, reference, *, replay_sha256, reference_sha256):
    """Compare caller-pinned reports; digests do not establish provenance."""
    _sha(replay_sha256)
    _sha(reference_sha256)
    if replay_sha256 == reference_sha256 or type(replay) is not dict:
        raise ValueError("separate inputs required")
    q = replay["quote_replay"]
    if (type(q) is not dict or q.get("schema") != "titan.fo.quote-replay-report.v1"
            or q.get("status") != "POSITION_CLOSED"
            or any(q.get(k) is not False for k in (
                "market_depth_authenticated", "broker_costs_reconciled", "actual_fills_verified",
                "strategy_performance_verified", "paper_order_authorized", "live_trading_authorized"))
            or type(q.get("broker_orders_transmitted")) is not int or q["broker_orders_transmitted"] != 0):
        raise ValueError("closed research-only report required")
    entry, exit_leg = q["entry"], q["exit"]
    if type(entry) is not dict or type(exit_leg) is not dict:
        raise ValueError("both model legs required")
    entry_at = aware_time(entry["observed_at"]).astimezone(IST)
    exit_at = aware_time(exit_leg["observed_at"]).astimezone(IST)
    if entry_at >= exit_at or entry_at.date() != exit_at.date():
        raise ValueError("same-session ordered observations required")
    model_id = _identity({**q, "session_date": entry_at.date().isoformat()})
    lot = model_id[4]
    model_buy, model_sell = _leg(entry, lot), _leg(exit_leg, lot)
    model_pnl = _pnl(model_buy, model_sell)
    start = _number(q["starting_cash_paise"], positive=True)
    end = _number(q["ending_cash_paise"])
    debit = model_buy[1] + model_buy[2]
    requested = _number(entry["requested_units"], positive=True)
    if (debit > start or end != start + model_pnl
            or requested < model_buy[0] or requested % lot
            or _number(exit_leg["requested_units"]) != model_buy[0]
            or _number(entry["cash_after_paise"]) != start - debit
            or _number(exit_leg["cash_after_paise"]) != end
            or _number(entry["inventory_after_units"]) != model_buy[0]
            or _number(exit_leg["inventory_after_units"]) != 0
            or _number(q["remaining_units"]) != 0 or _number(q["remaining_cost_basis_paise"]) != 0
            or _number(q["estimated_fees_paise"]) != model_buy[2] + model_sell[2]
            or any(type(q.get(k)) is not int or q[k] != model_pnl for k in
                   ("realized_net_pnl_paise", "closed_trade_net_pnl_paise"))):
        raise ValueError("model accounting inconsistent")

    require_fields(reference, ("schema", *IDENTITY, "source_document_sha256", "buy", "sell"))
    source_sha = _sha(reference["source_document_sha256"])
    if (reference["schema"] != "titan.fo.closed-reference.v1" or _identity(reference) != model_id
            or source_sha in (replay_sha256, reference_sha256)):
        raise ValueError("reference identity or scope mismatch")
    actual_buy = _leg(reference["buy"], lot, reference=True)
    actual_sell = _leg(reference["sell"], lot, reference=True)
    actual_pnl = _pnl(actual_buy, actual_sell)
    differences = {
        side: {name: actual - modeled for name, actual, modeled in zip(METRICS, ref, model, strict=True)}
        for side, ref, model in (("buy", actual_buy, model_buy), ("sell", actual_sell, model_sell))
    }
    differences["closed_net_pnl_paise"] = actual_pnl - model_pnl
    exact = all(v == 0 for leg in ("buy", "sell") for v in differences[leg].values())
    return {**_scope(), "status": "ARITHMETIC_MATCH_ONLY" if exact else "REFERENCE_DIFFERENCES",
            "replay_sha256": replay_sha256, "reference_sha256": reference_sha256,
            "source_document_sha256": source_sha, "reference_authentication_required": True,
            "differences_reference_minus_model": differences}


def _pinned(path, expected):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("linked private input blocked")
    value, digest = read_manifest(path)
    if not hmac.compare_digest(digest, _sha(expected)):
        raise ValueError("input digest mismatch")
    return value


def compare_files(replay_path, reference_path, *, replay_sha256, reference_sha256):
    replay = _pinned(replay_path, replay_sha256)
    reference = _pinned(reference_path, reference_sha256)
    return compare(replay, reference, replay_sha256=replay_sha256, reference_sha256=reference_sha256)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--replay", type=Path, required=True)
    p.add_argument("--reference", type=Path, required=True)
    p.add_argument("--replay-sha256", required=True)
    p.add_argument("--reference-sha256", required=True)
    a = p.parse_args(argv)
    try:
        result = compare_files(a.replay, a.reference, replay_sha256=a.replay_sha256,
                               reference_sha256=a.reference_sha256)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        print(json.dumps({**_scope(), "status": "BLOCKED"}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0 if result["status"] == "ARITHMETIC_MATCH_ONLY" else 3


if __name__ == "__main__":
    raise SystemExit(main())
