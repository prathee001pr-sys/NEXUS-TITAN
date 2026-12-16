"""Run eight existing strategies on a single operator-declared contract session.

Input is a CSV with timestamp,open,high,low,close,volume,underlying,expiry,
side,strike,lot_size,capital,spread_bps,slippage_per_side. Repeat metadata
on every row. Use FUT with strike 0 or CE/PE with a positive strike. Naive
times are IST. Each strategy runs an independent long-only simulation.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import sys
import tempfile
from dataclasses import asdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nexus_titan.cost.charges import IndianCostConfig
from nexus_titan.data.bounded_source import read_bounded_regular_file
from nexus_titan.data.canonical import REQUIRED_COLUMNS
from nexus_titan.research.backtest import load_candles, run_backtest
from nexus_titan.research.v6_strategies import AVAILABLE_STRATEGIES

META = ("underlying", "expiry", "side", "strike", "lot_size", "capital",
        "spread_bps", "slippage_per_side")
SCHEMA = "titan.fo.contract-job.v1"


def contract_session(raw):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
    names = reader.fieldnames or []
    fields = set(REQUIRED_COLUMNS).union(META)
    if set(names) != fields or len(names) != len(fields):
        raise ValueError("Expected one contract and exact OHLCV/metadata columns")
    first = None
    with tempfile.TemporaryDirectory() as directory:
        candles = Path(directory) / "candles.csv"
        with candles.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, REQUIRED_COLUMNS)
            writer.writeheader()
            for i, row in enumerate(reader):
                if i >= 375 or None in row or not all(row.values()):
                    raise ValueError("Invalid single-session CSV")
                meta = {k: row[k] for k in META}
                if first is None:
                    first = meta
                if meta != first:
                    raise ValueError("Mixed contract or assumptions")
                writer.writerow({k: row[k] for k in REQUIRED_COLUMNS})
        if not first:
            raise ValueError("Empty input")
        market, side = first["underlying"], first["side"]
        strike, lot = float(first["strike"]), int(first["lot_size"])
        capital, spread, slip = (float(first[k]) for k in META[-3:])
        expiry = date.fromisoformat(first["expiry"])
        if (market not in ("NIFTY", "BANKNIFTY") or side not in ("FUT", "CE", "PE")
                or not 0 <= strike <= 1e7 or (side == "FUT") != (strike == 0)
                or not 1 <= lot <= 100000 or not 0 < capital <= 1e12
                or not 0 < spread <= 1000 or not 0 < slip <= 10000):
            raise ValueError("Invalid contract or cost assumption")
        symbol = f"{market}.{expiry}.{side}.{strike}"
        bars = load_candles(candles, symbol, "1m")
    stamps = [datetime.fromisoformat(b["timestamp"]).astimezone(ZoneInfo("Asia/Kolkata"))
              for b in bars]
    start, end = stamps[0], stamps[-1]
    if (start.date() != end.date() or start.date() > expiry or start.weekday() >= 5
            or start.time() < time(9, 15) or end.time() >= time(15, 30)
            or start.second or start.microsecond
            or any(b - a != timedelta(minutes=1) for a, b in zip(stamps, stamps[1:]))):
        raise ValueError("Expected continuous unexpired one-minute IST session")
    if any(b["volume"] <= 0 or not b["volume"].is_integer()
           or b["low"] * (1 - spread / 10000) <= 2 * slip for b in bars):
        raise ValueError("Invalid volume or stress fill price")
    return bars, first, symbol, start.date(), lot, capital, spread, slip


def evaluate(path):
    return evaluate_bytes(read_bounded_regular_file(path, 1024 * 1024))


def evaluate_bytes(raw):
    bars, meta, symbol, day, lot, capital, spread, slip = contract_session(raw)
    costs = IndianCostConfig()
    options = meta["side"] != "FUT"
    settings = dict(instrument_symbol=symbol, starting_capital=capital,
                    instrument_type="OPTIONS" if options else "FUTURES",
                    instrument_lot_size=lot, quantity=lot, allow_short=False,
                    sizing_mode="capital_risk", risk_per_trade_pct=1.0,
                    stop_loss_pct=5.0, initial_margin_pct=20.0 if not options else 100.0,
                    entry_volume_cap_bps=100 if options else None,
                    use_indian_statutory_costs=True)
    scores = {}
    for name, build in AVAILABLE_STRATEGIES.items():
        strategy = build()
        if len(bars) <= strategy.warmup + 1:
            raise ValueError("Insufficient bars for full strategy comparison")
        scores[name] = {}
        for label, factor in (("base", 1), ("stress", 2)):
            result = run_backtest(bars, signal=strategy.get_signal, statutory_cost_config=costs,
                                  spread_bps=spread * factor, slippage_per_side=slip * factor,
                                  **settings)
            if not math.isclose(result.ending_capital - capital, result.net_profit, abs_tol=1e-6):
                raise ValueError("Unreconciled capital")
            scores[name][label] = {k: getattr(result, k) for k in (
                "total_trades", "winning_trades", "losing_trades", "net_profit",
                "total_fees", "ending_capital", "return_percent", "max_drawdown_percent",
                "profit_factor", "expectancy", "rejected_for_risk_count",
                "rejected_for_volume_cap_count", "reduced_for_volume_cap_count", "trade_log")}
    return dict(schema=SCHEMA, source_sha256=hashlib.sha256(raw).hexdigest(),
                source="OPERATOR_DECLARED_UNVERIFIED", session=day.isoformat(), bars=len(bars),
                contract=meta, assumptions=settings, indicative_costs=asdict(costs),
                scores=scores, research_only=True, real_market_data_verified=False,
                paper_order_authorized=False, live_trading_authorized=False,
                strategy_promotion_authorized=False, weight_change_authorized=False,
                broker_orders_transmitted=0, limitations=[
                    "Independent long-only runs. Stress doubles spread and per-side slippage.",
                    "Contract, calendar, historical charges, margin and fills are unverified.",
                    "Option entry cap assumes previous volume in units. No exit depth or futures cap.",
                    "No portfolio aggregation, settlement simulation or independent validation."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = json.dumps(evaluate(args.csv), allow_nan=False)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(payload)
