"""Offline multi-session CSV replay. The columns match run_research_contract.

Rows may interleave contracts, but each contract's minutes must be ordered.
Use one capital baseline. Positions and capital reset per contract/session.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from scripts.run_research_contract import META, REQUIRED_COLUMNS, evaluate_bytes
from nexus_titan.data.bounded_source import read_bounded_regular_file

LIMIT = 64
IST = ZoneInfo("Asia/Kolkata")
COLUMNS = (*REQUIRED_COLUMNS, *META)


def partition(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if sorted(reader.fieldnames or []) != sorted(COLUMNS):
        raise ValueError("Expected exact contract OHLCV columns")
    groups = {}
    capital = None
    last = {}
    for index, row in enumerate(reader):
        if index >= LIMIT * 375 or None in row or not all(row.values()):
            raise ValueError("Invalid or oversized batch")
        stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
        stamp = stamp.replace(tzinfo=IST) if stamp.tzinfo is None else stamp.astimezone(IST)
        expiry = date.fromisoformat(row["expiry"])
        strike = Decimal(row["strike"])
        if not strike.is_finite() or not 0 <= strike <= 10_000_000 or Decimal(str(float(strike))) != strike:
            raise ValueError("Ambiguous strike")
        contract = (row["underlying"], expiry, row["side"], strike)
        if contract in last and stamp <= last[contract]:
            raise ValueError("Out-of-order or duplicate contract minute")
        last[contract] = stamp
        if capital is None:
            capital = row["capital"]
        if row["capital"] != capital:
            raise ValueError("Use the same starting capital throughout")
        group = groups.setdefault((stamp.date(), contract), [])
        if len(groups) > LIMIT or len(group) >= 375:
            raise ValueError("Too many sessions or minutes")
        group.append(row)
    if not groups:
        raise ValueError("No observations")
    return groups


def summarize(parts):
    result = {}
    for name in parts[0]["scores"]:
        result[name] = {}
        for case in ("base", "stress"):
            rows = [part["scores"][name][case] for part in parts]
            result[name][case] = dict(
                trials=len(rows), trades=sum(r["total_trades"] for r in rows),
                zero_trade_trials=sum(r["total_trades"] == 0 for r in rows),
                profitable_trials=sum(r["net_profit"] > 0 for r in rows),
                mean_trial_return_pct=math.fsum(r["return_percent"] for r in rows)/len(rows),
                worst_trial_drawdown_pct=max(r["max_drawdown_percent"] for r in rows),
                total_modeled_fees=math.fsum(r["total_fees"] for r in rows),
                risk_rejections=sum(r["rejected_for_risk_count"] for r in rows))
    return result


def evaluate(path):
    raw = read_bounded_regular_file(path, 8 * 1024 * 1024)
    groups = partition(raw)
    parts = []
    for day, contract in sorted(groups):
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, COLUMNS)
        writer.writeheader()
        writer.writerows(groups[day, contract])
        part = evaluate_bytes(stream.getvalue().encode())
        if part["session"] != day.isoformat():
            raise ValueError("Session mismatch")
        # Retain every trial including risk vetoes. Bound batch size by dropping fills.
        for cases in part["scores"].values():
            for item in cases.values():
                item.pop("trade_log")
        parts.append(part)
    return dict(schema="titan.fo.contract-batch.v1", source="OPERATOR_DECLARED_UNVERIFIED",
                source_sha256=hashlib.sha256(raw).hexdigest(), research_only=True,
                live_trading_authorized=False, paper_order_authorized=False,
                weight_change_authorized=False, strategy_promotion_authorized=False,
                real_market_data_verified=False, broker_orders_transmitted=0,
                sessions=len({k[0] for k in groups}), contracts=len({k[1] for k in groups}),
                bars=sum(part["bars"] for part in parts), trials=parts, summary=summarize(parts),
                limitations=["Each contract session starts flat with independent capital.",
                             "Equal-weight trial means cannot be interpreted as portfolio returns.",
                             "No exchange calendar, expiry selection, rollover or actual fills verified."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = json.dumps(evaluate(args.csv), allow_nan=False)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(payload)
