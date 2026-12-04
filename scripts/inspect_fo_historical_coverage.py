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


def _assert_report(report, key, case):
    if (report["status"] != "STRUCTURAL_QA_PASSED_ONLY"
            or report["underlying"] != key[0]
            or report["plan_sha256"] != case["intake_sha256"]
            or report["manifest_sha256"] != case["manifest_sha256"]
            or any(report[k] is not False for k in _FLAGS)
            or type(report["broker_orders_transmitted"]) is not int
            or report["broker_orders_transmitted"] != 0
            or report["directional_oos"] is not None):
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


def inspect_historical_coverage(root, *, manifest_name="coverage.json", expected_sha256):
    root = _root(root)
    manifest = _safe_child(root, manifest_name)
    expected_sha256 = _hash(expected_sha256)
    plan, digest = read_manifest(manifest)
    if digest != expected_sha256:
        raise ValueError("coverage manifest digest mismatch")
    require_fields(plan, ("schema", "expected", "cases"))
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
        report = run_local_intake(directory)
        _assert_report(report, key, case)
        f, o = report["futures_sha256"], report["options_source_manifest_sha256"]
        if f in futures_seen or o in options_seen:
            raise ValueError("reused source evidence across distinct sessions")
        futures_seen.add(f)
        options_seen.add(o)
        reports[key] = report

    # Re-run bounded source validation after all cases, so a change to an earlier
    # case during a later one cannot leave a stale aggregate receipt.
    for key, (directory, case) in sorted(prepared.items()):
        again = run_local_intake(directory)
        _assert_report(again, key, case)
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
            "alignment_sha256", "plan_sha256", "manifest_sha256")}}
        for key, report in sorted(reports.items())
    ]
    markets = {}
    for underlying in ("NIFTY", "BANKNIFTY"):
        required = sum(k[0] == underlying for k in wanted)
        observed = sum(k[0] == underlying for k in reports)
        markets[underlying] = {"expected": required, "inspected": observed, "missing": required - observed}
    return {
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
