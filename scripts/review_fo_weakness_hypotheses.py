"""Private F&O weakness-to-hypothesis review; no training or execution."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.inspect_fo_historical_coverage import (
    _root, _hash, _FLAGS, inspect_historical_coverage,
)
from scripts.run_stage44_historical_fo_catalog import _safe_child
from nexus_titan.data.fo_manifest import iso_date
from nexus_titan.research.stage60_purged_oos import REGIME_NAMES, summarize_regime_counts


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode("utf-8")).hexdigest()


def _cohort(report):
    if (report["status"] != "DECLARED_COVERAGE_STRUCTURAL_ONLY"
            or report["missing_sessions"] != []
            or any(report[k] is not False for k in _FLAGS)
            or type(report["broker_orders_transmitted"]) is not int
            or report["broker_orders_transmitted"] != 0
            or report["session_oos"]["all_declared_sessions_inspected"] is not True
            or report["session_oos"]["real_market_performance_verified"] is not False
            or report["session_oos"]["cross_session_training_performed"] is not False):
        raise ValueError("complete review-only cohort required")
    cases = report["cases"]
    if (type(cases) is not list or not 1 <= len(cases) <= 12
            or report["expected_sessions"] != len(cases)
            or report["inspected_sessions"] != len(cases)):
        raise ValueError("bounded complete cohort required")
    seen, sources = set(), set()
    for case in cases:
        key = (case["underlying"], iso_date(case["session_date"]))
        if key[0] not in ("NIFTY", "BANKNIFTY") or key in seen:
            raise ValueError("invalid cohort session identity")
        seen.add(key)
        for field in ("futures_sha256", "options_source_manifest_sha256"):
            pin = _hash(case[field])
            if pin in sources:
                raise ValueError("reused cohort source")
            sources.add(pin)
    return seen, sources


def _market_counts(report, underlying):
    rows = [r["directional_oos"]["origin_regimes"]["by_regime"]
            for r in report["cases"] if r["underlying"] == underlying]
    return summarize_regime_counts(rows)


def build_hypotheses(discovery):
    """One fixed candidate change per observed weak market/regime; review only."""
    keys, _ = _cohort(discovery)
    pin = _hash(discovery["coverage_manifest_sha256"])
    last = max(day for _, day in keys).isoformat()
    result, data_tasks = [], []
    for market in sorted({u for u, _ in keys}):
        for regime, counts in _market_counts(discovery, market).items():
            if not counts["candidate_labels"]:
                continue
            reason = counts["review_reason"]
            if reason == "BELOW_HALF_CORRECT_REVIEW":
                item = {
                    "underlying": market, "regime": regime,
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
                data_tasks.append({"underlying": market, "regime": regime,
                                   "reason": reason, "observed_counts": counts})
    return {
        "schema": "titan.fo.weakness-hypotheses.v1",
        "discovery_coverage_sha256": pin,
        "discovery_last_session": last,
        "hypotheses": result, "data_review_tasks": data_tasks,
        "strategy_promotion_authorized": False,
        "policy_change_authorized": False, "training_performed": False,
        "real_market_performance_verified": False,
        "live_trading_authorized": False, "broker_orders_transmitted": 0,
    }


def compare_hypotheses(discovery, validation):
    """Compare abstention candidates on a later independent cohort, never fit."""
    old, old_sources = _cohort(discovery)
    new, new_sources = _cohort(validation)
    if max(day for _, day in old) >= min(day for _, day in new):
        raise ValueError("validation must follow every discovery session")
    if old_sources & new_sources:
        raise ValueError("source reuse across research cohorts")
    if {u for u, _ in old} != {u for u, _ in new}:
        raise ValueError("matching cohort market sets required")
    plan = build_hypotheses(discovery)
    validation_pin = _hash(validation["coverage_manifest_sha256"])
    comparisons = []
    for item in plan["hypotheses"]:
        rows = _market_counts(validation, item["underlying"])
        removed = rows[item["regime"]]
        n = sum(r["directional_predictions"] for r in rows.values())
        c = sum(r["correct_directions"] for r in rows.values())
        dn, dc = removed["directional_predictions"], removed["correct_directions"]
        rn, rc = n-dn, c-dc
        enough = dn >= item["minimum_validation_regime_predictions"] and rn >= item["minimum_validation_retained_predictions"]
        # Exact count cross-products; increased hit rate is not increased P&L.
        improved = rc*n > c*rn if enough else None
        comparisons.append({
            "hypothesis_sha256": item["hypothesis_sha256"],
            "underlying": item["underlying"], "regime": item["regime"],
            "baseline_predictions": n, "baseline_correct": c,
            "candidate_predictions": rn, "candidate_correct": rc,
            "removed_predictions": dn, "removed_correct": dc,
            "baseline_hit_rate_bps_floor": c*10000//n if n else None,
            "candidate_hit_rate_bps_floor": rc*10000//rn if rn else None,
            "retained_prediction_bps_floor": rn*10000//n if n else None,
            "review_status": ("INSUFFICIENT_VALIDATION_SAMPLE" if not enough else
                              "HIGHER_DIRECTIONAL_HIT_RATE_REVIEW" if improved else
                              "NO_DIRECTIONAL_HIT_RATE_IMPROVEMENT"),
            "candidate_approved": False,
        })
    return {
        "schema": "titan.fo.weakness-validation.v1",
        "discovery": plan, "validation_coverage_sha256": validation_pin,
        "validation_first_session": min(day for _, day in new).isoformat(),
        "comparisons": comparisons,
        "validation_is_independently_authenticated": False,
        "actual_pnl_verified": False, "policy_change_authorized": False,
        "strategy_promotion_authorized": False, "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }


def run_review(root, *, discovery_directory, discovery_sha256,
               validation_directory=None, validation_sha256=None):
    root = _root(root)
    first = _safe_child(root, discovery_directory)
    discovery_sha256 = _hash(discovery_sha256)
    discovery = inspect_historical_coverage(first, expected_sha256=discovery_sha256)
    if validation_directory is None and validation_sha256 is None:
        return build_hypotheses(discovery)
    if validation_directory is None or validation_sha256 is None:
        raise ValueError("both validation inputs required")
    second = _safe_child(root, validation_directory)
    if first == second:
        raise ValueError("distinct cohort directories required")
    validation_sha256 = _hash(validation_sha256)
    validation = inspect_historical_coverage(second, expected_sha256=validation_sha256)
    result = compare_hypotheses(discovery, validation)
    # Late cooperative rechecks on both cohorts; not an adversarial FS guarantee.
    if (inspect_historical_coverage(first, expected_sha256=discovery_sha256) != discovery
            or inspect_historical_coverage(second, expected_sha256=validation_sha256) != validation):
        raise ValueError("cohort evidence changed")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--discovery-directory", required=True)
    parser.add_argument("--discovery-sha256", required=True)
    parser.add_argument("--validation-directory")
    parser.add_argument("--validation-sha256")
    args = parser.parse_args(argv)
    try:
        result = run_review(args.root, discovery_directory=args.discovery_directory,
                            discovery_sha256=args.discovery_sha256,
                            validation_directory=args.validation_directory,
                            validation_sha256=args.validation_sha256)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RuntimeError, RecursionError) as exc:
        print(json.dumps({"status": "BLOCKED", "failure_type": type(exc).__name__,
                          "live_trading_authorized": False, "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
