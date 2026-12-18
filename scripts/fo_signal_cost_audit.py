"""Offline long-only contract replay. python -m scripts.fo_signal_cost_audit INPUT.zip OUTPUT.json

One fully funded lot per opportunity. The six entry phases are alternatives,
never a portfolio. Volume is a trailing eligibility proxy, not a fill guarantee.
Same indicative cost scenario for every date, no historical tax verification.
"""

import argparse, csv, hashlib, io, json
from decimal import Decimal as D, ROUND_CEILING, ROUND_FLOOR
from pathlib import Path
from scripts.run_fo_walkforward import prepare, unpack, read_bounded_regular_file
from scripts.agent_selective_review import decisions
from nexus_titan.cost.charges import IndianCostConfig, calculate_indian_trade_costs

RULES = ("original", "follow_through", "adaptive", "reversal")
SCENARIOS = {
    "base": (1, 1, 100),
    "friction": (1, 2, 100),
    "delay": (2, 1, 100),
    "thin": (1, 1, 500),
}


def fill(price, tick, spread, slip, multiple, buy):
    move = (price * spread / 20000 + slip) * multiple
    raw = price + move if buy else price - move
    result = (raw / tick).to_integral_value(
        rounding=ROUND_CEILING if buy else ROUND_FLOOR
    ) * tick
    if result <= 0:
        raise ValueError("Cost assumption exhausts price")
    return result


def trade(rows, i, tick, scenario):
    delay, multiple, participation = SCENARIOS[scenario]
    j = i + delay
    # Exit at a subsequent open, never the same bar as a new entry.
    if j + 5 >= len(rows):
        return "end"
    row = rows[i]
    qty = int(row["lot_size"])
    if min(int(r["volume"]) for r in rows[i - 4 : i + 1]) < qty * participation:
        return "volume"
    spread, slip = D(row["spread_bps"]), D(row["slippage_per_side"])
    a, b = (D(rows[k]["open"]) for k in (j, j + 5))
    entry = fill(a, tick, spread, slip, multiple, True)
    exit_price = fill(b, tick, spread, slip, multiple, False)
    instrument = "FUTURES" if row["side"] == "FUT" else "OPTIONS"

    def fee(side, p):
        return D(
            str(
                calculate_indian_trade_costs(
                    side, float(p), qty, instrument
                ).total_charges
            )
        )

    buy_fee = fee("BUY", entry)
    if entry * qty + buy_fee > D(row["capital"]):
        return "capital"
    charges = buy_fee + fee("SELL", exit_price)
    gross = (b - a) * qty
    friction = ((entry - a) + (b - exit_price)) * qty
    return dict(
        gross=gross, impact=friction, fees=charges, net=gross - friction - charges
    )


def summarize(trades):
    equity = peak = drawdown = D(0)
    for t in trades:
        equity += t["net"]
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return dict(
        trades=len(trades),
        wins=sum(t["net"] > 0 for t in trades),
        closed_drawdown=float(round(drawdown, 2)),
        **{
            k: float(round(sum((t[k] for t in trades), D(0)), 2))
            for k in ("gross", "impact", "fees", "net")
        }
    )


def audit(raw):
    manifest, sessions = prepare(raw)
    _, parts = unpack(raw)

    def read(key):
        return csv.DictReader(io.StringIO(parts[key].decode("utf-8-sig")))

    ticks = {r["id"]: D(r["tick_size"]) for r in read("contracts.csv")}
    calendar = {r["session"]: ticks[r["id"]] for r in read("calendar.csv")}
    buckets = {k: [{p: [] for p in RULES} for _ in range(6)] for k in SCENARIOS}
    rejects = {k: dict(volume=0, capital=0, end=0) for k in SCENARIOS}
    buys = 0
    # Detect relabelled or vertically shifted paths across archives.
    shape = hashlib.sha256()
    for day, data in sessions:
        rows = list(csv.DictReader(io.StringIO(data.decode())))
        origin = D(rows[0]["open"])
        for row in rows:
            shifted = [
                format((D(row[k]) - origin).normalize(), "f")
                for k in ("open", "high", "low", "close")
            ]
            shape.update((",".join(shifted) + "\n").encode("ascii"))
        bars = [
            dict(
                timestamp=r["timestamp"],
                **{k: float(r[k]) for k in ("open", "high", "low", "close", "volume")}
            )
            for r in rows
        ]
        positions = {r["timestamp"]: i for i, r in enumerate(rows)}
        for event in decisions(bars):
            if event["side"] != "BUY":
                continue
            i = positions[event["at"]]
            buys += 1
            for scenario, phases in buckets.items():
                result = trade(rows, i, calendar[day], scenario)
                if isinstance(result, str):
                    rejects[scenario][result] += 1
                    continue
                for rule in RULES:
                    if event[rule]:
                        phases[i % 6][rule].append(result)
    config = IndianCostConfig()
    return dict(
        source=manifest["source"],
        archive_sha256=hashlib.sha256(raw).hexdigest(),
        session_relative_ohlc_sha256=shape.hexdigest(),
        market=rows[0]["underlying"],
        side=rows[0]["side"],
        sessions=len(sessions),
        bars=len(sessions) * 375,
        first=sessions[0][0],
        last=sessions[-1][0],
        buys=buys,
        rejections=rejects,
        cost_version=config.version,
        dates_before_cost_schedule=sum(
            day < config.effective_date for day, _ in sessions
        ),
        cost_schedule_verified=False,
        market_data_verified=False,
        research_only=True,
        paper_order_authorized=False,
        live_trading_authorized=False,
        phases={
            k: [{p: summarize(items) for p, items in phase.items()} for phase in phases]
            for k, phases in buckets.items()
        },
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = audit(read_bounded_regular_file(args.archive, 8 * 1024 * 1024))
    with args.output.open("x") as f:
        json.dump(result, f, sort_keys=True, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
