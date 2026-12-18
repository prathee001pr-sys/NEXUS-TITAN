"""Research-only two-stage strategy review with disjoint history bundles.
Freeze the policy before sourcing test prices. Keep the printed digest separately.
A digest detects changes relative to that record. It cannot prove blindness.
"""

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.run_fo_walkforward import evaluate, unique, read_bounded_regular_file

FLAGS = dict(
    research_only=True,
    real_market_data_verified=False,
    live_trading_authorized=False,
    paper_order_authorized=False,
    weight_change_authorized=False,
    strategy_promotion_authorized=False,
    broker_orders_transmitted=0,
)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def cohort(r):
    c = r["trials"][0]["contract"]
    return [r["manifest"]["source"]] + [
        c[k]
        for k in ("underlying", "side", "capital", "spread_bps", "slippage_per_side")
    ]


def freeze(r):
    training = r["trials"]
    means = {
        name: math.fsum(t["scores"][name]["stress"]["return_percent"] for t in training)
        / len(training)
        for name in sorted(training[0]["scores"])
    }
    winner = max(means, key=means.get)
    return dict(
        schema="titan.fo.freeze.v1",
        training_sha256=r["source_sha256"],
        cohort=cohort(r),
        train_end=training[-1]["session"],
        sessions=len(training),
        means=means,
        strategy=winner if means[winner] > 0 else None,
        **FLAGS
    )


def encode(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def score(policy, r):
    trials = r["trials"]
    if (
        cohort(r) != policy["cohort"]
        or r["source_sha256"] == policy["training_sha256"]
        or trials[0]["session"] <= policy["train_end"]
    ):
        raise ValueError("Cohort change or overlapping holdout")
    chosen = policy["strategy"]
    # First supplied session is a gap. Never update the frozen choice.
    test = trials[1:]
    cases = {}
    for case in ("base", "stress"):
        daily = []
        for t in test:
            row = t["scores"][chosen][case] if chosen else {}
            daily.append(
                dict(
                    day=t["session"],
                    net=row.get("net_profit", 0),
                    fees=row.get("total_fees", 0),
                    trades=row.get("total_trades", 0),
                    risk_rejections=row.get("rejected_for_risk_count", 0),
                    drawdown_pct=row.get("max_drawdown_percent", 0),
                )
            )
        net = [x["net"] for x in daily]
        cases[case] = dict(
            daily=daily,
            mean_net=math.fsum(net) / len(net),
            worst_net=min(net),
            positive=sum(n > 0 for n in net),
            negative=sum(n < 0 for n in net),
            flat_traded=sum(x["net"] == 0 and x["trades"] > 0 for x in daily),
            no_trade=sum(x["trades"] == 0 for x in daily),
            worst_intraday_drawdown_pct=max(x["drawdown_pct"] for x in daily),
        )
    return dict(
        schema="titan.fo.locked-review.v1",
        policy_sha256=digest(encode(policy)),
        test_sha256=r["source_sha256"],
        strategy=chosen,
        cohort=policy["cohort"],
        excluded=trials[0]["session"],
        cases=cases,
        stress_sign_flips=sum(
            a["net"] > 0 and b["net"] <= 0
            for a, b in zip(cases["base"]["daily"], cases["stress"]["daily"])
        ),
        blind_verified=False,
        limitations=[
            "Declared contracts and dates. No independent provenance or proof of unseen prices.",
            "No portfolio compounding or live eligibility.",
        ],
        **FLAGS
    )


def review(training, policy_path, pin, holdout):
    raw = read_bounded_regular_file(policy_path, 16384)
    if digest(raw) != pin:
        raise ValueError("Frozen digest changed")
    policy = json.loads(raw, object_pairs_hook=unique)
    if encode(freeze(evaluate(training))) != raw:
        raise ValueError("Training replay changed")
    return score(policy, evaluate(holdout))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("training", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--holdout", type=Path)
    p.add_argument("--policy", type=Path)
    p.add_argument("--pin")
    args = p.parse_args()
    if any([args.holdout, args.policy, args.pin]) and not all(
        [args.holdout, args.policy, args.pin]
    ):
        p.error("Provide --holdout, --policy and --pin together")
    obj = (
        review(args.training, args.policy, args.pin, args.holdout)
        if args.holdout
        else freeze(evaluate(args.training))
    )
    raw = encode(obj)
    with args.output.open("xb") as f:
        f.write(raw)
    print(digest(raw))
