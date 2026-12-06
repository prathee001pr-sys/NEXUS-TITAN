"""Cross-batch private Indian F&O coverage and directional evidence inventory.

Replays the existing bounded coverage auditor, not caller-supplied scores.
No external authentication, training, strategy promotion, or order authority.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.inspect_fo_historical_coverage import (
    _root, _hash, _key, _FLAGS, _summarize_oos, _pooled_regimes,
    inspect_historical_coverage,
)
from scripts.run_stage44_historical_fo_catalog import _safe_child
from nexus_titan.data.fo_manifest import read_manifest, require_fields
from nexus_titan.research.fo_regime_review import _digest

SCHEMA = "titan.fo.cross-batch-coverage.v1"
MAX_BATCHES = 16
MAX_SESSIONS = 192


def _keys(rows, limit):
    if type(rows) is not list or not 1 <= len(rows) <= limit:
        raise ValueError("Bounded session declarations required")
    result = set()
    for row in rows:
        require_fields(row, ("underlying", "session_date"))
        key = _key(row)
        if key in result:
            raise ValueError("Duplicate declared session")
        result.add(key)
    return result


def _identity(key):
    return {"underlying": key[0], "session_date": key[1].isoformat()}


def run(root, *, expected_sha256):
    root = _root(root)
    path = _safe_child(root, "coverage-index.json")
    index, pin = read_manifest(path)
    if pin != _hash(expected_sha256):
        raise ValueError("Coverage index pin mismatch")
    require_fields(index, ("schema", "research_profile", "expected", "batches"))
    profile = index["research_profile"]
    if index["schema"] != SCHEMA or profile not in ("structural", "session-oos"):
        raise ValueError("Unsupported coverage index scope")
    wanted = _keys(index["expected"], MAX_SESSIONS)
    batches = index["batches"]
    if type(batches) is not list or not 1 <= len(batches) <= MAX_BATCHES:
        raise ValueError("Bounded coverage batch list required")
    assigned, directories, pins = set(), set(), set()
    prepared = []
    for entry in batches:
        require_fields(entry, ("directory", "manifest_sha256"))
        folder = _safe_child(root, entry["directory"])
        digest = _hash(entry["manifest_sha256"])
        if not folder.is_dir() or folder in directories or digest in pins:
            raise ValueError("Duplicate or invalid batch")
        directories.add(folder)
        pins.add(digest)
        plan, actual = read_manifest(_safe_child(folder, "coverage.json"))
        if actual != digest or plan.get("research_profile", "structural") != profile:
            raise ValueError("Batch pin or profile mismatch")
        keys = _keys(plan["expected"], 12)
        if not keys <= wanted or keys & assigned:
            raise ValueError("Unexpected or overlapping batch sessions")
        assigned |= keys
        prepared.append((folder, digest, keys))

    def inspect_one(folder, digest, keys):
        report = inspect_historical_coverage(folder, expected_sha256=digest)
        if (report["coverage_manifest_sha256"] != digest
                or report["expected_sessions"] != len(keys)
                or report["status"] not in ("DECLARED_COVERAGE_STRUCTURAL_ONLY",
                                            "INCOMPLETE_DECLARED_COVERAGE")
                or any(report[k] is not False for k in _FLAGS)
                or type(report["broker_orders_transmitted"]) is not int
                or report["broker_orders_transmitted"] != 0):
            raise ValueError("Batch receipt scope mismatch")
        observed = {_key(c) for c in report["cases"]}
        missing = {_key(c) for c in report["missing_sessions"]}
        if (observed & missing or observed | missing != keys
                or len(observed) != len(report["cases"])
                or len(missing) != len(report["missing_sessions"])
                or len(observed) != report["inspected_sessions"]
                or bool(missing) != (report["status"] == "INCOMPLETE_DECLARED_COVERAGE")
                or (profile == "session-oos") != ("session_oos" in report)):
            raise ValueError("Batch coverage receipt mismatch")
        return report

    reports = [inspect_one(*item) for item in prepared]
    observed, source_pins = {}, set()
    for report in reports:
        for case in report["cases"]:
            key = _key(case)
            digests = {_hash(case["futures_sha256"]), _hash(case["options_source_manifest_sha256"])}
            if key in observed or len(digests) != 2 or digests & source_pins:
                raise ValueError("Cross-batch source or session reused")
            observed[key] = case
            source_pins |= digests

    # The second pass detects changes during later batches; no filesystem lock
    # or external source authenticity is implied.
    if any(inspect_one(*item) != report for item, report in zip(prepared, reports, strict=True)):
        raise ValueError("Batch evidence changed during audit")
    if read_manifest(path)[1] != pin:
        raise ValueError("Coverage index changed")

    missing = wanted - observed.keys()
    details = [observed[key] for key in sorted(observed)]
    markets = {}
    for market in ("NIFTY", "BANKNIFTY"):
        rows = [row for row in details if row["underlying"] == market]
        count = sum(key[0] == market for key in wanted)
        markets[market] = {"expected": count, "inspected": len(rows), "missing": count-len(rows)}
        if profile == "session-oos":
            markets[market].update(directional=_summarize_oos(rows), regimes=_pooled_regimes(rows))
    return {
        "schema": "titan.fo.cross-batch-coverage-report.v1",
        "status": "INCOMPLETE_DECLARED_COVERAGE" if missing else "DECLARED_COVERAGE_STRUCTURAL_ONLY",
        "index_sha256": pin, "profile": profile, "batches_inspected": len(reports),
        "expected_sessions": len(wanted), "inspected_sessions": len(observed),
        "missing_sessions": [_identity(k) for k in sorted(missing)],
        "unassigned_sessions": [_identity(k) for k in sorted(wanted-assigned)],
        "batch_receipts": [{"manifest_sha256": r["coverage_manifest_sha256"],
                            "receipt_sha256": _digest(r),
                            "inspected_sessions": r["inspected_sessions"]} for r in reports],
        "by_underlying": markets,
        "case_source_inventory": [{k: row[k] for k in ("underlying","session_date","futures_sha256",
                                  "options_source_manifest_sha256")} for row in details],
        "cross_session_training_performed": False, "official_calendar_authenticated": False,
        "real_market_performance_verified": False, "production_ready": False,
        **{k: False for k in _FLAGS}, "broker_orders_transmitted": 0,
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--index-sha256", required=True)
    args = p.parse_args(argv)
    try:
        report = run(args.root, expected_sha256=args.index_sha256)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RuntimeError):
        print(json.dumps({"status": "BLOCKED", "live_trading_authorized": False,
                          "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0 if report["status"] == "DECLARED_COVERAGE_STRUCTURAL_ONLY" else 3


if __name__ == "__main__":
    raise SystemExit(main())
