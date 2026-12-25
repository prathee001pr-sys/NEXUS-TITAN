"""Offline matched comparisons. Rule disagreement is not independent agent evidence."""

import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from scripts.run_agent_evaluation_v2 import (
    replay,
    synthetic,
    REGIMES,
    MINUTE,
    load_csv,
    market_cohort_digest,
    consensus_matrix,
)

IST = timezone(timedelta(hours=5, minutes=30))
POLICIES = ("original", "agreement", "wick_filter", "combined", "follow_through")


def classify(history, side):
    """Last closed bar vs preceding 19 bars, in signed price coordinates."""
    if len(history) != 20 or side not in ("BUY", "SELL"):
        raise ValueError("invalid window or direction")
    sign = 1 if side == "BUY" else -1
    field = "high" if sign == 1 else "low"
    level = max(sign * b[field] for b in history[:-1])
    last = history[-1]
    if sign * last[field] <= level:
        return "inside", None
    return (
        "closed_outside" if sign * last["close"] > level else "wick_only"
    ), sign * level


def observations(rows):
    if len(rows) < 25:
        raise ValueError("Need at least 25 one-minute bars")
    stamps = [datetime.fromisoformat(b["timestamp"]) for b in rows]
    if (
        any(t.utcoffset() is None for t in stamps)
        or any(b - a != MINUTE for a, b in zip(stamps, stamps[1:]))
        or stamps[0].astimezone(IST).date() != stamps[-1].astimezone(IST).date()
    ):
        raise ValueError("Require one contiguous IST day")
    for i, event in enumerate(replay(rows), 19):
        if i + 5 >= len(rows):
            break
        side = event["baseline"]
        if side not in ("BUY", "SELL"):
            continue
        if event["predicted_at"] != rows[i]["timestamp"]:
            raise ValueError("misaligned replay")
        kind, level = classify(rows[i - 19 : i + 1], side)
        agreement = event["selective"] == event["confirmation"] == side
        clean = kind != "wick_only"
        sign = 1 if side == "BUY" else -1
        end = rows[i + 5]["close"]
        delta = sign * (end - rows[i]["close"])
        yield dict(
            at=event["predicted_at"],
            side=side,
            kind=kind,
            level=level,
            original=True,
            agreement=agreement,
            wick_filter=clean,
            combined=agreement and clean,
            follow_through=agreement
            and clean
            and (
                kind != "closed_outside"
                or (i >= 20 and classify(rows[i - 20 : i], side)[0] == "closed_outside")
            ),
            outcome="correct" if delta > 0 else "wrong" if delta < 0 else "flat",
            failed=kind == "closed_outside" and sign * (end - level) <= 0,
        )


def score(events):
    result = {}
    for policy in POLICIES:
        kept = [e for e in events if e[policy]]

        def count(label, subset):
            return sum(e["outcome"] == label for e in subset)

        result[policy] = dict(
            calls=len(kept),
            correct=count("correct", kept),
            wrong=count("wrong", kept),
            flat=count("flat", kept),
            wrong_avoided=count("wrong", events) - count("wrong", kept),
            correct_lost=count("correct", events) - count("correct", kept),
            close_breakouts=sum(e["kind"] == "closed_outside" for e in kept),
            failed_breakouts=sum(e["failed"] for e in kept),
        )
    return result


def review(sessions):
    all_events = []
    details = []
    seen = set()
    for name, rows in sessions:
        digest = market_cohort_digest(rows)
        if digest in seen:
            raise ValueError("duplicate input")
        seen.add(digest)
        events = list(observations(rows))
        details.append(
            dict(
                name=name,
                sha256=digest,
                bars=len(rows),
                holds=len(rows) - 24 - len(events),
                scores=score(events),
            )
        )
        all_events.extend(events)
    if not details:
        raise ValueError("empty review")
    checks = consensus_matrix()
    if not all(c["passed"] for c in checks):
        raise ValueError("consensus regression")
    return dict(
        research_only=True,
        live_trading_authorized=False,
        paper_order_authorized=False,
        horizon_minutes=5,
        consensus_probes=checks,
        sessions=details,
        total=score(all_events),
        groups={
            key: score([e for e in all_events if e["kind"] == key or e["side"] == key])
            for key in ("BUY", "SELL", "inside", "wick_only", "closed_outside")
        },
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--csv", type=Path, nargs="+")
    args = parser.parse_args()
    if args.csv:
        sessions = ((str(i), load_csv(path)[0]) for i, path in enumerate(args.csv))
    else:
        sessions = (
            (f"{regime}-{seed}", synthetic(seed, regime))
            for regime in REGIMES
            for seed in range(43100, 43110)
        )
    report = review(sessions)
    report["source"] = "unverified_csv" if args.csv else "synthetic"
    with args.output.open("x", encoding="utf8") as f:
        json.dump(report, f, sort_keys=True, allow_nan=False, indent=2)


if __name__ == "__main__":
    main()
