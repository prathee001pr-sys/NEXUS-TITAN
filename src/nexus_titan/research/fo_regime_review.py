"""Shared single-regime abstention research. Counts convey no approval."""

import hashlib
import json


def _digest(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
            "utf-8"
        )
    ).hexdigest()


def proposals_for_regimes(market, regimes, pin, last):
    result, data_tasks = [], []
    for regime, counts in regimes.items():
        if not counts["candidate_labels"]:
            continue
        reason = counts["review_reason"]
        if reason == "BELOW_HALF_CORRECT_REVIEW":
            item = {
                "underlying": market,
                "regime": regime,
                "change": "ABSTAIN_IN_THIS_REGIME_ONLY",
                "baseline": "FIXED_STAGE60_MA_3_5",
                "discovery_coverage_sha256": pin,
                "discovery_last_session": last,
                "discovery_counts": counts,
                "minimum_validation_regime_predictions": 30,
                "minimum_validation_retained_predictions": 30,
                "status": "UNTESTED_RESEARCH_HYPOTHESIS",
            }
            result.append({**item, "hypothesis_sha256": _digest(item)})
        elif reason in ("NO_PREDICTIONS", "INSUFFICIENT_DIAGNOSTIC_SAMPLE"):
            data_tasks.append(
                {
                    "underlying": market,
                    "regime": regime,
                    "reason": reason,
                    "observed_counts": counts,
                }
            )
    return result, data_tasks


def compare_regime_candidate(item, rows):
    removed = rows[item["regime"]]
    n = sum(r["directional_predictions"] for r in rows.values())
    c = sum(r["correct_directions"] for r in rows.values())
    dn, dc = removed["directional_predictions"], removed["correct_directions"]
    rn, rc = n - dn, c - dc
    enough = (
        dn >= item["minimum_validation_regime_predictions"]
        and rn >= item["minimum_validation_retained_predictions"]
    )
    # Exact count cross-products; increased hit rate is not increased P&L.
    improved = rc * n > c * rn if enough else None
    return {
        "hypothesis_sha256": item["hypothesis_sha256"],
        "underlying": item["underlying"],
        "regime": item["regime"],
        "baseline_predictions": n,
        "baseline_correct": c,
        "candidate_predictions": rn,
        "candidate_correct": rc,
        "removed_predictions": dn,
        "removed_correct": dc,
        "baseline_hit_rate_bps_floor": c * 10000 // n if n else None,
        "candidate_hit_rate_bps_floor": rc * 10000 // rn if rn else None,
        "retained_prediction_bps_floor": rn * 10000 // n if n else None,
        "review_status": (
            "INSUFFICIENT_VALIDATION_SAMPLE"
            if not enough
            else "HIGHER_DIRECTIONAL_HIT_RATE_REVIEW"
            if improved
            else "NO_DIRECTIONAL_HIT_RATE_IMPROVEMENT"
        ),
        "candidate_approved": False,
    }
