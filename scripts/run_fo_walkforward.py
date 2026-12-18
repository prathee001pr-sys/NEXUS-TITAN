"""Offline research on a bounded, pinned contract history ZIP.

See FIELDS for exact UTF-8 CSV headers. Only regular full IST sessions.
Each calendar row declares one contract to test on one day. Include all
eligible dates in advance. Volume must be in units. All source declarations
are unverified. Selection is exploratory and grants no permissions.
"""

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sys
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from scripts.run_contract_batch import COLUMNS, IST, evaluate_bytes
from nexus_titan.data.bounded_source import read_bounded_regular_file

FIELDS = {
    "contracts.csv": "id,underlying,expiry,side,strike,lot_size,tick_size",
    "calendar.csv": "session,id",
    "minutes.csv": "id,timestamp,open,high,low,close,volume",
}
SCHEMA = "titan.fo.walkforward.v1"


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("Repeated JSON field")
    return dict(items)


def number(s, lower=0, upper=10**9):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,12})(?:\.[0-9]{1,8})?", s):
        raise ValueError("Noncanonical numeric value")
    n = Decimal(s)
    if not lower <= n <= upper:
        raise ValueError("Value outside bounds")
    return n


def day(s):
    value = date.fromisoformat(s)
    if value.isoformat() != s:
        raise ValueError("Use YYYY-MM-DD")
    return value


def unpack(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if sorted(z.namelist()) != sorted([*FIELDS, "manifest.json"]):
            raise ValueError("Unexpected, missing or duplicate ZIP entry")

        def read(name, limit):
            info = z.getinfo(name)
            if info.file_size > limit or info.flag_bits & 1:
                raise ValueError("Oversized or encrypted entry")
            return z.read(info)

        m = json.loads(read("manifest.json", 4096), object_pairs_hook=unique)
        if (
            not isinstance(m, dict)
            or set(m)
            != {
                "source",
                "sha256",
                "capital",
                "spread_bps",
                "slippage_per_side",
                "timezone",
                "volume_unit",
                "timestamp_label",
            }
            or m["source"] not in ("synthetic", "operator_history")
            or (m["timezone"], m["volume_unit"], m["timestamp_label"])
            != ("Asia/Kolkata", "units", "start")
            or not isinstance(m["sha256"], dict)
            or set(m["sha256"]) != set(FIELDS)
        ):
            raise ValueError("Invalid manifest")
        for key, limit in (
            ("capital", 10**12),
            ("spread_bps", 1000),
            ("slippage_per_side", 10000),
        ):
            if not isinstance(m[key], str) or number(m[key], upper=limit) <= 0:
                raise ValueError("Missing cost or capital assumption")
        contents = {}
        for name in FIELDS:
            buf = read(name, 4 * 1024 * 1024 if name == "minutes.csv" else 32768)
            if hashlib.sha256(buf).hexdigest() != m["sha256"][name]:
                raise ValueError("Member hash mismatch")
            contents[name] = buf
    return m, contents


def prepare(raw):
    m, contents = unpack(raw)

    def rows(name, limit):
        reader = csv.reader(
            io.StringIO(contents[name].decode("utf-8-sig")), strict=True
        )
        fields = FIELDS[name].split(",")
        if next(reader, None) != fields:
            raise ValueError("Invalid header in " + name)
        for n, row in enumerate(reader):
            if n >= limit or len(row) != len(fields) or not all(row):
                raise ValueError("Invalid row count or width in " + name)
            yield row

    contracts = {}
    identities = set()
    for key, market, expiry, side, strike, lot, tick in rows("contracts.csv", 64):
        identity = (market, day(expiry), side, number(strike))
        if (
            not re.fullmatch("[A-Za-z0-9_-]{1,40}", key)
            or key in contracts
            or identity in identities
            or market not in ("NIFTY", "BANKNIFTY")
            or side not in ("CE", "PE", "FUT")
            or (side == "FUT") != (identity[-1] == 0)
            or not re.fullmatch("[1-9][0-9]{0,4}", lot)
            or number(tick) <= 0
        ):
            raise ValueError("Ambiguous contract master")
        identities.add(identity)
        contracts[key] = (market, expiry, side, strike, lot, Decimal(tick))
    plan = {}
    cohort = set()
    for session, key in rows("calendar.csv", 64):
        d = day(session)
        if (
            key not in contracts
            or d in plan
            or d.weekday() > 4
            or d > day(contracts[key][1])
        ):
            raise ValueError("Unknown, duplicate or expired session")
        cohort.add((contracts[key][0], contracts[key][2]))
        plan[d] = key
    if len(cohort) != 1 or len(plan) < 6 or set(contracts) != set(plan.values()):
        raise ValueError("Require 6–64 dates, one market and side, no unused contracts")
    streams = {d: io.StringIO() for d in plan}
    writers = {d: csv.writer(streams[d]) for d in plan}
    for writer in writers.values():
        writer.writerow(COLUMNS)
    count = dict.fromkeys(plan, 0)
    for key, stamp, o, h, l, c, vol in rows("minutes.csv", 64 * 375):
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:00\+05:30", stamp):
            raise ValueError("Use start-labelled IST minutes")
        t = datetime.fromisoformat(stamp)
        d = t.date()
        if (
            plan.get(d) != key
            or count[d] >= 375
            or t
            != datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
            + timedelta(minutes=count[d])
        ):
            raise ValueError("Unexpected instrument, gap, duplicate or order")
        *meta, tick = contracts[key]
        a, b, e, f = map(number, (o, h, l, c))
        if (
            not 0 < e <= min(a, f) <= max(a, f) <= b
            or any(x % tick for x in (a, b, e, f))
            or vol == "0"
            or not re.fullmatch(r"0|[1-9][0-9]{0,11}", vol)
            or int(vol) % int(meta[-1])
        ):
            raise ValueError("OHLC, tick, zero volume or lot mismatch")
        writers[d].writerow(
            [
                stamp,
                o,
                h,
                l,
                c,
                vol,
                *meta,
                m["capital"],
                m["spread_bps"],
                m["slippage_per_side"],
            ]
        )
        count[d] += 1
    if set(count.values()) != {375}:
        raise ValueError("Incomplete calendar coverage")
    return m, [(d.isoformat(), streams[d].getvalue().encode()) for d in sorted(plan)]


def walk(trials):
    dates = [t["session"] for t in trials]
    if not 6 <= len(dates) <= 64 or dates != sorted(set(dates)):
        raise ValueError("Expected distinct chronological trials")
    names = sorted(trials[0]["scores"])
    if len(names) != 8 or any(sorted(t["scores"]) != names for t in trials):
        raise ValueError("Strategy universe changed")
    folds = []
    for i in range(4, len(trials)):
        train = trials[: i - 1]
        ranks = {}
        for name in names:
            scores = [t["scores"][name]["stress"] for t in train]
            ranks[name] = math.fsum(s["return_percent"] for s in scores) / len(scores)
        winner = max(names, key=ranks.get)
        if ranks[winner] <= 0:
            winner = None
        fold = dict(
            train_end=dates[i - 2],
            train_sessions=i - 1,
            excluded=dates[i - 1],
            test=dates[i],
            strategy=winner,
            train_stress_means=ranks,
        )
        for case in ("base", "stress"):
            s = trials[i]["scores"][winner][case] if winner else {}
            fold[case] = {
                k: s.get(k, 0)
                for k in (
                    "net_profit",
                    "total_fees",
                    "total_trades",
                    "return_percent",
                    "max_drawdown_percent",
                    "rejected_for_risk_count",
                )
            }
        folds.append(fold)
    summary = {}
    for case in ("base", "stress"):
        rows = [f[case] for f in folds]
        summary[case] = dict(
            mean_return_pct=math.fsum(r["return_percent"] for r in rows) / len(rows),
            mean_net_per_trial=math.fsum(r["net_profit"] for r in rows) / len(rows),
            positive_sessions=sum(r["net_profit"] > 0 for r in rows),
            trades=sum(r["total_trades"] for r in rows),
            worst_intraday_drawdown_pct=max(r["max_drawdown_percent"] for r in rows),
        )
    return dict(
        folds=folds,
        summary=summary,
        abstentions=sum(f["strategy"] is None for f in folds),
    )


def evaluate(path):
    raw = read_bounded_regular_file(path, 8 * 1024 * 1024)
    manifest, sessions = prepare(raw)
    trials = []
    for label, buf in sessions:
        part = evaluate_bytes(buf)
        if part["session"] != label or part["bars"] != 375:
            raise ValueError("Engine session mismatch")
        for cases in part["scores"].values():
            for score in cases.values():
                score.pop("trade_log")
        trials.append(part)
    return dict(
        schema=SCHEMA,
        source_sha256=hashlib.sha256(raw).hexdigest(),
        manifest=manifest,
        trials=trials,
        analysis=walk(trials),
        research_only=True,
        real_market_data_verified=False,
        live_trading_authorized=False,
        paper_order_authorized=False,
        broker_orders_transmitted=0,
        strategy_promotion_authorized=False,
        weight_change_authorized=False,
        limitations=[
            "Declared calendar, contract selection, charges and fills unverified.",
            "Independent daily capital resets. No compounded portfolio or final blind holdout.",
            "Expanding stress mean, one declared session gap, alphabetical ties, cash if nonpositive.",
        ],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--csv", "--input", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    data = json.dumps(evaluate(args.csv), allow_nan=False)
    with args.output.open("x", encoding="utf-8") as f:
        f.write(data)
