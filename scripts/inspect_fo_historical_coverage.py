"""Pinned multi-session Indian F&O structural coverage; offline only."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from nexus_titan.data.fo_manifest import aware_time, iso_date, read_manifest, require_fields
from scripts.run_fo_local_intake import run_local_intake
from nexus_titan.research.stage60_purged_oos import REGIME_NAMES, summarize_regime_counts
from scripts.run_stage44_historical_fo_catalog import _safe_child

_HASH = re.compile(r"[0-9a-f]{64}")
_FLAGS = (
    "vendor_authenticated", "licence_authenticated", "exchange_metadata_authenticated",
    "market_coverage_verified", "real_market_backtest_verified", "paper_order_authorized",
    "strategy_promotion_authorized", "live_trading_authorized",
)


def _hash(value):
    if type(value) is not str or not _HASH.fullmatch(value):
        raise ValueError("canonical SHA-256 required")
    return value


def _key(row):
    if type(row["underlying"]) is not str or row["underlying"] not in ("NIFTY", "BANKNIFTY"):
        raise ValueError("unsupported underlying")
    return row["underlying"], iso_date(row["session_date"])


def _root(path):
    path = Path(path).absolute()
    if not path.is_dir() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("nonlinked private root required")
    return path.resolve(strict=True)


def _assert_report(report, key, case, profile):
    if (report["status"] != "STRUCTURAL_QA_PASSED_ONLY"
            or report["underlying"] != key[0]
            or report["plan_sha256"] != case["intake_sha256"]
            or report["manifest_sha256"] != case["manifest_sha256"]
            or any(report[k] is not False for k in _FLAGS)
            or type(report["broker_orders_transmitted"]) is not int
            or report["broker_orders_transmitted"] != 0
            or (profile == "structural" and report["directional_oos"] is not None)):
        raise ValueError("intake report identity or scope mismatch")
    zone = ZoneInfo("Asia/Kolkata")
    for field in ("first_option_observed_at", "last_option_observed_at"):
        if aware_time(report[field]).astimezone(zone).date() != key[1]:
            raise ValueError("session date mismatch")
    for field in ("futures_bars", "option_snapshots", "aligned_observations"):
        if type(report[field]) is not int or report[field] <= 0:
            raise ValueError("positive observed counts required")
    for field in ("futures_sha256", "options_inventory_sha256", "options_source_manifest_sha256", "alignment_sha256"):
        _hash(report[field])
    if profile == "session-oos":
        _validate_oos(report)


def _validate_oos(report):
    oos = report["directional_oos"]
    config = {"initial_train_bars": 60, "holdout_bars": 30, "embargo_bars": 5,
              "max_folds": 8, "fast_ma_bars": 3, "slow_ma_bars": 5,
              "minimum_oos_predictions": 100}
    if (type(oos) is not dict or report["futures_bars"] != 375
            or oos["scope"] != "FIXED_MA_DIRECTIONAL_OOS_NOT_FO_BACKTEST_PNL"
            or oos["profile"] != "session" or oos["configuration"] != config
            or any(type(oos["configuration"][k]) is not int for k in config)
            or type(oos["fold_count"]) is not int or oos["fold_count"] != 8
            or type(oos["candidate_labels"]) is not int or oos["candidate_labels"] != 232
            or any(oos[k] is not False for k in (
                "execution_or_options_pnl_reconciled", "global_risk_veto_verified",
                "options_pnl_verified", "actual_fills_verified",
                "strategy_promotion_authorized", "live_trading_authorized"))):
        raise ValueError("session OOS scope or configuration mismatch")
    n, c = oos["directional_predictions"], oos["correct_directions"]
    if (type(n) is not int or type(c) is not int or not 0 <= c <= n <= 232
            or oos["sample_sufficient"] is not (n >= 100)):
        raise ValueError("inconsistent OOS counts")
    for k in ("evidence_sha256", "replay_scorecard_sha256"):
        _hash(oos[k])
    _validate_regimes(oos)


def _validate_regimes(oos):
    info = oos["origin_regimes"]
    if (info["schema"] != "titan.fo.origin-regime-diagnostic.v1"
            or type(info["lookback_completed_closes"]) is not int
            or info["lookback_completed_closes"] != 5
            or info["trend_efficiency_threshold"] != "1/2"
            or info["oos_evidence_sha256"] != oos["evidence_sha256"]
            or info["review_only"] is not True
            or info["strategy_promotion_authorized"] is not False
            or info["real_market_performance_verified"] is not False
            or set(info["by_regime"]) != set(REGIME_NAMES)):
        raise ValueError("regime scope mismatch")
    rows = info["by_regime"]
    fields = ("candidate_labels", "directional_predictions", "correct_directions")
    for row in rows.values():
        if any(type(row[k]) is not int or not 0 <= row[k] <= 232 for k in fields):
            raise ValueError("invalid regime count")
    if (any(sum(row[k] for row in rows.values()) != oos[k] for k in fields)
            or rows != summarize_regime_counts([rows])):
        raise ValueError("regime totals or diagnostic mismatch")


def _pooled_regimes(reports):
    return summarize_regime_counts([r["directional_oos"]["origin_regimes"]["by_regime"] for r in reports])


def _summarize_oos(reports):
    rows = [r["directional_oos"] for r in reports]
    predictions = sum(r["directional_predictions"] for r in rows)
    correct = sum(r["correct_directions"] for r in rows)
    return {
        "sessions": len(rows),
        "candidate_labels": sum(r["candidate_labels"] for r in rows),
        "directional_predictions": predictions,
        "correct_directions": correct,
        "neutral_labels": sum(r["candidate_labels"] for r in rows) - predictions,
        "hit_rate_bps_floor": correct * 10000 // predictions if predictions else None,
        "sessions_meeting_local_sample_floor": sum(r["sample_sufficient"] for r in rows),
        "actual_pnl_verified": False,
        "strategy_promotion_authorized": False,
    }


def inspect_historical_coverage(root, *, manifest_name="coverage.json", expected_sha256):
    root = _root(root)
    manifest = _safe_child(root, manifest_name)
    expected_sha256 = _hash(expected_sha256)
    plan, digest = read_manifest(manifest)
    if digest != expected_sha256:
        raise ValueError("coverage manifest digest mismatch")
    require_fields(plan, ("schema", "expected", "cases"), ("research_profile",))
    profile = plan.get("research_profile", "structural")
    if type(profile) is not str or profile not in ("structural", "session-oos"):
        raise ValueError("unknown pinned research profile")
    if plan["schema"] != "titan.fo.historical-coverage.v1":
        raise ValueError("unsupported coverage schema")
    expected, cases = plan["expected"], plan["cases"]
    if type(expected) is not list or not 1 <= len(expected) <= 732:
        raise ValueError("expected sessions must contain 1..732 entries")
    if type(cases) is not list or not 0 <= len(cases) <= 12:
        raise ValueError("case count must be 0..12 per batch")
    wanted = set()
    for row in expected:
        require_fields(row, ("underlying", "session_date"))
        key = _key(row)
        if key in wanted:
            raise ValueError("duplicate expected session")
        wanted.add(key)
    prepared = {}
    used_dirs = set()
    for row in cases:
        require_fields(row, ("underlying", "session_date", "directory", "intake_sha256", "manifest_sha256"))
        key = _key(row)
        if key not in wanted or key in prepared:
            raise ValueError("unexpected or repeated case identity")
        directory = _safe_child(root, row["directory"])
        if not directory.is_dir() or directory in used_dirs:
            raise ValueError("duplicate or invalid case directory")
        used_dirs.add(directory)
        pins = row["manifest_sha256"]
        if type(pins) is not list or not 2 <= len(pins) <= 33:
            raise ValueError("bounded manifest pins required")
        for pin in pins:
            _hash(pin)
        _hash(row["intake_sha256"])
        if read_manifest(_safe_child(directory, "intake.json"))[1] != row["intake_sha256"]:
            raise ValueError("intake plan pin mismatch")
        prepared[key] = (directory, row)

    reports = {}
    futures_seen = set()
    options_seen = set()
    for key, (directory, case) in sorted(prepared.items()):
        report = run_local_intake(directory, directional_oos=True, oos_profile="session") if profile == "session-oos" else run_local_intake(directory)
        _assert_report(report, key, case, profile)
        f, o = report["futures_sha256"], report["options_source_manifest_sha256"]
        if f in futures_seen or o in options_seen:
            raise ValueError("reused source evidence across distinct sessions")
        futures_seen.add(f)
        options_seen.add(o)
        reports[key] = report

    # Re-run bounded source validation after all cases, so a change to an earlier
    # case during a later one cannot leave a stale aggregate receipt.
    for key, (directory, case) in sorted(prepared.items()):
        again = run_local_intake(directory, directional_oos=True, oos_profile="session") if profile == "session-oos" else run_local_intake(directory)
        _assert_report(again, key, case, profile)
        if again != reports[key]:
            raise ValueError("case evidence changed during coverage audit")
    if read_manifest(_safe_child(root, manifest_name))[1] != digest:
        raise ValueError("coverage manifest changed during audit")

    def identity(key):
        return {"underlying": key[0], "session_date": key[1].isoformat()}

    missing = sorted(wanted - reports.keys())
    details = [
        {**identity(key), **{field: report[field] for field in (
            "futures_bars", "option_snapshots", "aligned_observations",
            "futures_sha256", "options_inventory_sha256", "options_source_manifest_sha256",
            "alignment_sha256", "plan_sha256", "manifest_sha256", "declared_dataset_classes")}}
        for key, report in sorted(reports.items())
    ]
    if profile == "session-oos":
        for detail, (_, report) in zip(details, sorted(reports.items())):
            detail["directional_oos"] = report["directional_oos"]
    markets = {}
    for underlying in ("NIFTY", "BANKNIFTY"):
        required = sum(k[0] == underlying for k in wanted)
        observed = sum(k[0] == underlying for k in reports)
        markets[underlying] = {"expected": required, "inspected": observed, "missing": required - observed}
    research = None
    if profile == "session-oos":
        research = {"scope": "FIXED_SESSION_LOCAL_DIRECTIONAL_DIAGNOSTIC_ONLY",
                    "all_declared_sessions_inspected": not missing,
                    "overall": _summarize_oos(reports.values()),
                    "by_underlying": {u: _summarize_oos(r for k, r in reports.items() if k[0] == u)
                                      for u in ("NIFTY", "BANKNIFTY")},
                    "origin_regimes": {"overall": _pooled_regimes(reports.values()),
                                       "by_underlying": {u: _pooled_regimes(r for k, r in reports.items() if k[0] == u)
                                                         for u in ("NIFTY", "BANKNIFTY")},
                                       "review_only": True, "strategy_promotion_authorized": False},
                    "cross_session_training_performed": False,
                    "real_market_performance_verified": False}
    return {
        **({"session_oos": research, "all_inspected_futures_minute_grids_structurally_verified": bool(reports)}
           if research is not None else {}),
        "schema": "titan.fo.historical-coverage-report.v1",
        "status": "INCOMPLETE_DECLARED_COVERAGE" if missing else "DECLARED_COVERAGE_STRUCTURAL_ONLY",
        "coverage_manifest_sha256": digest,
        "expected_sessions": len(wanted),
        "inspected_sessions": len(reports),
        "missing_sessions": [identity(key) for key in missing],
        "by_underlying": markets,
        "cases": details,
        "official_calendar_authenticated": False,
        "full_session_minute_grid_verified": False,
        **{flag: False for flag in _FLAGS},
        "broker_orders_transmitted": 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--manifest", default="coverage.json")
    parser.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        report = inspect_historical_coverage(args.root, manifest_name=args.manifest,
                                             expected_sha256=args.manifest_sha256)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RuntimeError, RecursionError) as exc:
        print(json.dumps({"status": "BLOCKED", "failure_type": type(exc).__name__,
                          "live_trading_authorized": False, "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0 if report["status"] == "DECLARED_COVERAGE_STRUCTURAL_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
