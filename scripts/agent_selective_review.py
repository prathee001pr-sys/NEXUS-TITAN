"""Session-local abstention audit. Run python -m scripts.agent_selective_review --output new.json."""

import argparse
import json
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path

from scripts.agent_breakout_review import (
    observations,
    market_cohort_digest,
    load_csv,
    MINUTE,
)
from scripts.run_agent_evaluation_v2 import REGIMES, synthetic, _stress_bars


def decisions(rows):
    """Only reconsider calls blocked by follow-through. Keep five disjoint time lanes.

    Each decision uses the previous 12 resolved, non-flat veto outcomes at the
    same minute modulo five, including shadow outcomes of rejected calls.
    No outcomes cross a session boundary. Default to the original analyst.
    """
    history = defaultdict(lambda: deque(maxlen=12))
    pending = deque()
    origin = datetime.fromisoformat(rows[0]["timestamp"]) if rows else None
    for event in observations(rows):
        minute = (datetime.fromisoformat(event["at"]) - origin) // MINUTE
        while pending and pending[0][0] <= minute:
            _, lane, outcome = pending.popleft()
            if outcome != "flat":
                history[lane].append(outcome == "wrong")
        lane = minute % 5
        sample = history[lane]
        blocked = not event["follow_through"]
        veto = blocked and len(sample) >= 6 and 3 * sum(sample) >= 2 * len(sample)
        # Three consecutive moves against the analyst after a directional run.
        sign = 1 if event["side"] == "BUY" else -1
        turn = (
            blocked
            and minute >= 12
            and all(
                sign * (rows[j]["close"] - rows[j - 1]["close"]) < 0
                for j in range(minute - 2, minute + 1)
            )
            and sum(
                sign * (rows[j]["close"] - rows[j - 1]["close"]) > 0
                for j in range(minute - 11, minute - 2)
            )
            >= 7
        )
        yield dict(
            event,
            reversal=not turn,
            adaptive=not veto,
            prior=len(sample),
            errors=sum(sample),
            lane=lane,
        )
        if blocked:
            pending.append((minute + 5, lane, event["outcome"]))


def metrics(events):
    out = {}
    for policy in ("original", "follow_through", "adaptive", "reversal"):
        kept = [x for x in events if x[policy]]
        dropped = [x for x in events if not x[policy]]
        avoided = sum(x["outcome"] == "wrong" for x in dropped)
        lost = sum(x["outcome"] == "correct" for x in dropped)
        out[policy] = dict(
            calls=len(kept),
            wrong=sum(x["outcome"] == "wrong" for x in kept),
            flat=sum(x["outcome"] == "flat" for x in kept),
            correct=sum(x["outcome"] == "correct" for x in kept),
            wrong_avoided=avoided,
            correct_lost=lost,
            equal_weight_balance=avoided - lost,
            failed_breakouts=sum(x["failed"] for x in kept),
            breakouts=sum(x["kind"] == "closed_outside" for x in kept),
        )
    return out


def audit(sessions):
    seen = set()
    results = []
    pooled = []
    for label, rows in sessions:
        digest = market_cohort_digest(rows)
        if digest in seen:
            raise ValueError("duplicate session")
        seen.add(digest)
        events = list(decisions(rows))
        pooled.extend(events)
        results.append(
            dict(label=label, digest=digest, bars=len(rows), scores=metrics(events))
        )
    if not results:
        raise ValueError("no sessions")
    return dict(
        research_only=True,
        live_trading_authorized=False,
        paper_order_authorized=False,
        sessions=results,
        scores=metrics(pooled),
        sides={
            side: metrics([e for e in pooled if e["side"] == side])
            for side in ("BUY", "SELL")
        },
        lanes=[metrics([e for e in pooled if e["lane"] == i]) for i in range(5)],
    )


def challenge():
    for kind, generate in [("base", synthetic), ("shock", _stress_bars)]:
        for regime in REGIMES:
            if kind == "shock" and regime == "RANGE":
                continue
            for seed in range(76200, 76220):
                yield f"{kind}-{regime}-{seed}", generate(seed, regime)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.csv:
        sessions = ((str(i), load_csv(p)[0]) for i, p in enumerate(args.csv))
    else:
        sessions = challenge()
    data = audit(sessions)
    data["source"] = "unverified_csv" if args.csv else "synthetic"
    with args.output.open("x") as f:
        json.dump(data, f, allow_nan=False, sort_keys=True, indent=2)


if __name__ == "__main__":
    main()
