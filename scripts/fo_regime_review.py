"""Compare frozen and adaptive long-only policies in offline contract replays.
The first later session is excluded from both scoring and adaptation.
Optional diagnostics live only in a new directory separate from production.
"""

import argparse
import csv
import io
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.fo_locked_review import (
    FLAGS,
    digest,
    encode,
    evaluate,
    freeze,
    score,
    read_bounded_regular_file,
)
from scripts.run_fo_walkforward import prepare
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore

RULES = dict(window=5, efficiency=0.20, cooldown=2, minimum_matching_sessions=3)
MODES = ("fixed", "rolling", "guarded", "regime")


def classify(closes):
    """Signed net movement divided by total absolute price movement."""
    if len(closes) != 375 or not all(math.isfinite(x) and x > 0 for x in closes):
        raise ValueError("Invalid session")
    travel = math.fsum(abs(a - b) for a, b in zip(closes, closes[1:]))
    if not travel:
        return "flat"
    ratio = (closes[-1] - closes[0]) / travel
    if ratio >= RULES["efficiency"]:
        return "up"
    if ratio <= -RULES["efficiency"]:
        return "down"
    return "range"


def load(path):
    r = evaluate(path)
    raw = read_bounded_regular_file(path, 8 * 1024 * 1024)
    if digest(raw) != r["source_sha256"]:
        raise ValueError("Changed input")
    for t, (date, buf) in zip(r["trials"], prepare(raw)[1], strict=True):
        if t["session"] != date:
            raise ValueError("Date mismatch")
        t["regime"] = classify(
            [float(x["close"]) for x in csv.DictReader(io.StringIO(buf.decode()))]
        )
    return r


def pick(history, names):
    recent = history[-RULES["window"] :]
    means = {
        k: math.fsum(t["scores"][k]["stress"]["return_percent"] for t in recent)
        / len(recent)
        for k in names
    }
    best = max(means, key=means.get)
    return best if means[best] > 0 else None


def decide(history, fixed, names, paused):
    prior = history[-1]["regime"]
    roll = pick(history, names)
    # Train only on completed next-session outcomes following the same prior state.
    matched = [
        b
        for a, b in zip(history, history[1:])
        if a["regime"] == prior and not b.get("after_gap")
    ]
    candidate = (
        pick(matched, names)
        if len(matched) >= RULES["minimum_matching_sessions"]
        else roll
    )
    picks = dict(fixed=fixed, rolling=roll, guarded=roll, regime=candidate)
    reasons = {}
    for mode, choice in picks.items():
        why = "selected" if choice else "nonpositive"
        if mode == "regime" and prior in ("down", "flat"):
            why = "prior_" + prior
        elif mode in paused and paused[mode] > 0:
            why = "cooldown"
        if why != "selected":
            picks[mode] = None
        reasons[mode] = why
    return dict(
        prior_state=prior,
        last_seen=history[-1]["session"],
        matches=len(matched),
        choices=picks,
        reasons=reasons,
    )


def metrics(rows):
    active = [s for s in rows if s["total_trades"]]
    return dict(
        sessions=len(rows),
        traded_sessions=len(active),
        losses=sum(s["net_profit"] < 0 for s in rows),
        wins=sum(s["net_profit"] > 0 for s in rows),
        trades=sum(s["total_trades"] for s in rows),
        fees=math.fsum(s["total_fees"] for s in rows),
        mean_net=math.fsum(s["net_profit"] for s in rows) / len(rows),
        worst_intraday_pct=max(s["max_drawdown_percent"] for s in rows),
        risk_rejections=sum(s["rejected_for_risk_count"] for s in rows),
    )


def simulate(train, later):
    policy = freeze(train)
    baseline = score(policy, later)
    names = sorted(policy["means"])
    history = list(train["trials"])
    test = later["trials"][1:]
    sessions = [t["session"] for t in history + later["trials"]]
    if sessions != sorted(set(sessions)) or len(names) != 8 or len(test) < 5:
        raise ValueError("Insufficient or overlapping evidence")
    paused = {"guarded": 0, "regime": 0}
    journal = []
    failures = []
    keys = (
        "net_profit",
        "total_trades",
        "total_fees",
        "max_drawdown_percent",
        "rejected_for_risk_count",
    )
    for i, t in enumerate(test):
        decision = decide(history, policy["strategy"], names, paused)
        outcomes = {}
        for mode, k in decision["choices"].items():
            outcomes[mode] = {
                case: {field: t["scores"][k][case][field] if k else 0 for field in keys}
                for case in ("base", "stress")
            }
            if mode in paused:
                paused[mode] = max(0, paused[mode] - 1)
            net = outcomes[mode]["stress"]["net_profit"]
            if net < 0:
                if mode in paused:
                    paused[mode] = RULES["cooldown"]
                failures.append(
                    dict(
                        day=t["session"],
                        policy=mode,
                        strategy=k,
                        stress_net=net,
                        prior=decision["prior_state"],
                        observed=t["regime"],
                    )
                )
        if (
            outcomes["fixed"]["stress"]["net_profit"]
            != baseline["cases"]["stress"]["daily"][i]["net"]
        ):
            raise ValueError("Inconsistent fixed result")
        journal.append(
            dict(
                day=t["session"],
                decision=decision,
                observed=t["regime"],
                outcomes=outcomes,
            )
        )
        history.append(dict(t, after_gap=i == 0))
    summary = {
        mode: {
            case: metrics([j["outcomes"][mode][case] for j in journal])
            for case in ("base", "stress")
        }
        for mode in MODES
    }
    cards = {
        k: {
            case: metrics([t["scores"][k][case] for t in test])
            for case in ("base", "stress")
        }
        for k in names
    }
    return dict(
        schema="titan.fo.regime-review.v1",
        rules=dict(RULES),
        cohort=policy["cohort"],
        training_sha256=train["source_sha256"],
        later_sha256=later["source_sha256"],
        excluded=baseline["excluded"],
        summary=summary,
        strategy_cards=cards,
        journal=journal,
        failures=failures,
        blind_verified=False,
        independent_validation=False,
        limitations=[
            "Contract price direction, not underlying index regime. Prior declared session only.",
            "Independent daily capital resets. No live or agent-level attribution.",
            "No strategy promotion or automatic training.",
        ],
        **FLAGS
    )


def checkpoint(store, r):
    evidence = digest(encode(r))
    now = datetime.now(timezone.utc).isoformat()
    records = [
        LearningRecord(
            "fo-loss-" + digest(encode([evidence, event])),
            "offline-fo-loss",
            encode(event).decode(),
            "offline-replay",
            now,
            0.0,
            evidence,
            ("diagnostic", r["cohort"][0]),
        )
        for event in r["failures"]
    ]
    return store.add_learnings_once(records)


def run(training, later, out):
    report = simulate(load(training), load(later))
    out.mkdir(mode=0o700, exist_ok=False)
    store = LearningStore(out / "diagnostics.sqlite")
    added = checkpoint(store, report)
    if added != len(report["failures"]) or checkpoint(store, report) != 0:
        raise ValueError("Diagnostic replay mismatch")
    (out / "report.json").write_bytes(encode(report))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("training", "later", "out"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(encode(run(args.training, args.later, args.out)["summary"]).decode())
