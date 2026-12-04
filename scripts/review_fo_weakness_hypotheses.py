"""Private F&O weakness-to-hypothesis review; no training or execution."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.inspect_fo_historical_coverage import (
    _root, _hash, _FLAGS, inspect_historical_coverage,
)
from scripts.run_stage44_historical_fo_catalog import _safe_child
from nexus_titan.data.fo_manifest import iso_date, read_manifest, require_fields
from nexus_titan.research.fo_regime_review import _digest, compare_regime_candidate, proposals_for_regimes
from nexus_titan.research.stage60_purged_oos import summarize_regime_counts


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
        candidates, tasks = proposals_for_regimes(market, _market_counts(discovery, market), pin, last)
        result.extend(candidates)
        data_tasks.extend(tasks)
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
        comparisons.append(compare_regime_candidate(item, rows))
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


def build_registration(discovery, schedule):
    """Pin a fixed candidate set and an explicit later session schedule."""
    old, _ = _cohort(discovery)
    if type(schedule) is not list or not 1 <= len(schedule) <= 12:
        raise ValueError("bounded validation schedule required")
    keys = set()
    for row in schedule:
        require_fields(row, ("underlying", "session_date"))
        key = (row["underlying"], iso_date(row["session_date"]))
        if key[0] not in ("NIFTY", "BANKNIFTY") or key in keys:
            raise ValueError("invalid or repeated validation identity")
        keys.add(key)
    if min(day for _, day in keys) <= max(day for _, day in old):
        raise ValueError("registration must schedule later sessions")
    if {u for u, _ in keys} != {u for u, _ in old}:
        raise ValueError("registered market set mismatch")
    plan = build_hypotheses(discovery)
    body = {
        "schema": "titan.fo.research-registration.v1",
        "discovery_coverage_sha256": plan["discovery_coverage_sha256"],
        "discovery_plan_sha256": _digest(plan),
        "hypothesis_sha256": [item["hypothesis_sha256"] for item in plan["hypotheses"]],
        "validation_sessions": [{"underlying": u, "session_date": day.isoformat()}
                                for u, day in sorted(keys)],
        "research_protocol": "FIXED_STAGE60_SINGLE_REGIME_ABSTENTION_V1",
        "independent_registration_time_verified": False,
        "strategy_promotion_authorized": False,
        "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }
    return {**body, "registration_id": _digest(body)}


def compare_registered(discovery, validation, registration):
    expected = build_registration(discovery, registration["validation_sessions"])
    # Canonical bytes reject bool/int substitutions and all unexpected fields.
    if _digest(expected) != _digest(registration):
        raise ValueError("registration content or hypothesis lineage mismatch")
    actual, _ = _cohort(validation)
    wanted = {(r["underlying"], iso_date(r["session_date"]))
              for r in expected["validation_sessions"]}
    if actual != wanted:
        raise ValueError("validation sessions do not match registration")
    result = compare_hypotheses(discovery, validation)
    return {**result, "registration_id": expected["registration_id"],
            "registration_content_matches": True,
            "independent_registration_time_verified": False,
            "automatic_learning_authorized": False}


def run_registered_review(root, *, discovery_directory, discovery_sha256,
                          registration_name, registration_sha256,
                          validation_directory=None, validation_sha256=None):
    root = _root(root)
    path = _safe_child(root, registration_name)
    declared, pin = read_manifest(path)
    if pin != _hash(registration_sha256):
        raise ValueError("registration input bytes mismatch")
    first = _safe_child(root, discovery_directory)
    discovery_sha256 = _hash(discovery_sha256)
    discovery = inspect_historical_coverage(first, expected_sha256=discovery_sha256)
    if validation_directory is None and validation_sha256 is None:
        require_fields(declared, ("schema", "validation_sessions"))
        if declared["schema"] != "titan.fo.registration-schedule.v1":
            raise ValueError("unsupported schedule schema")
        result = build_registration(discovery, declared["validation_sessions"])
    else:
        if validation_directory is None or validation_sha256 is None:
            raise ValueError("both validation inputs required")
        second = _safe_child(root, validation_directory)
        if second == first:
            raise ValueError("distinct cohorts required")
        validation_sha256 = _hash(validation_sha256)
        validation = inspect_historical_coverage(second, expected_sha256=validation_sha256)
        result = compare_registered(discovery, validation, declared)
        if inspect_historical_coverage(second, expected_sha256=validation_sha256) != validation:
            raise ValueError("validation changed during registered review")
    if (inspect_historical_coverage(first, expected_sha256=discovery_sha256) != discovery
            or read_manifest(_safe_child(root, registration_name))[1] != pin):
        raise ValueError("registration inputs changed during review")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--discovery-directory", required=True)
    parser.add_argument("--discovery-sha256", required=True)
    parser.add_argument("--validation-directory")
    parser.add_argument("--validation-sha256")
    parser.add_argument("--registration-name", help="pinned schedule (discovery only) or registration (validation)")
    parser.add_argument("--registration-sha256")
    args = parser.parse_args(argv)
    try:
        common = dict(discovery_directory=args.discovery_directory, discovery_sha256=args.discovery_sha256,
                      validation_directory=args.validation_directory, validation_sha256=args.validation_sha256)
        if args.registration_name is not None or args.registration_sha256 is not None:
            if args.registration_name is None or args.registration_sha256 is None:
                raise ValueError("both registration inputs required")
            result = run_registered_review(args.root, registration_name=args.registration_name,
                                           registration_sha256=args.registration_sha256, **common)
        else:
            result = run_review(args.root, **common)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RuntimeError, RecursionError) as exc:
        print(json.dumps({"status": "BLOCKED", "failure_type": type(exc).__name__,
                          "live_trading_authorized": False, "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
