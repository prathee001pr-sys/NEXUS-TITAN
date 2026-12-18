"""Rebuild private, pinned F&O research experience history; review only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.inspect_fo_historical_coverage import _root, _hash
from scripts.review_fo_weakness_hypotheses import _digest, run_registered_review
from scripts.run_stage44_historical_fo_catalog import _safe_child
from nexus_titan.data.fo_manifest import read_manifest, require_fields, iso_date

_FIELDS = ("directory", "discovery_directory", "discovery_sha256",
           "registration_name", "registration_sha256",
           "validation_directory", "validation_sha256")


def inspect_research_memory(root, *, index_name="research-memory.json", expected_sha256):
    root = _root(root)
    index, pin = read_manifest(_safe_child(root, index_name))
    if pin != _hash(expected_sha256):
        raise ValueError("research index digest mismatch")
    require_fields(index, ("schema", "entries"))
    if index["schema"] != "titan.fo.research-memory-index.v1":
        raise ValueError("unsupported research memory schema")
    entries = index["entries"]
    if type(entries) is not list or not 1 <= len(entries) <= 4:
        raise ValueError("research memory requires 1..4 entries per inspection")
    prepared = []
    directories, registrations, session_keys = set(), set(), set()
    for item in entries:
        require_fields(item, _FIELDS)
        folder = _safe_child(root, item["directory"])
        if not folder.is_dir() or folder in directories:
            raise ValueError("reused or invalid research directory")
        directories.add(folder)
        for field in ("discovery_sha256", "registration_sha256", "validation_sha256"):
            _hash(item[field])
        registration, digest = read_manifest(_safe_child(folder, item["registration_name"]))
        if digest != item["registration_sha256"]:
            raise ValueError("registration byte digest mismatch")
        reg_id = _hash(registration["registration_id"])
        if reg_id in registrations:
            raise ValueError("duplicate research registration")
        registrations.add(reg_id)
        sessions = registration["validation_sessions"]
        if type(sessions) is not list or not 1 <= len(sessions) <= 12:
            raise ValueError("invalid validation schedule")
        for row in sessions:
            require_fields(row, ("underlying", "session_date"))
            key = (row["underlying"], iso_date(row["session_date"]))
            if key[0] not in ("NIFTY", "BANKNIFTY") or key in session_keys:
                raise ValueError("validation session reused in research history")
            session_keys.add(key)
        kwargs = {k: item[k] for k in _FIELDS if k != "directory"}
        prepared.append((folder, kwargs, reg_id))

    def inspect_one(folder, kwargs, reg_id):
        result = run_registered_review(folder, **kwargs)
        if (result["registration_id"] != reg_id
                or result["registration_content_matches"] is not True
                or any(result[key] is not False for key in (
                    "independent_registration_time_verified", "automatic_learning_authorized",
                    "strategy_promotion_authorized", "live_trading_authorized",
                    "policy_change_authorized", "actual_pnl_verified"))
                or type(result["broker_orders_transmitted"]) is not int
                or result["broker_orders_transmitted"] != 0
                or any(row["candidate_approved"] is not False for row in result["comparisons"])):
            raise ValueError("research memory receipt scope mismatch")
        return result

    reports = [inspect_one(*row) for row in prepared]
    # Repeat bounded inspections before returning, not a guarantee against an
    # adversarial concurrent filesystem writer or authenticated chronology.
    if any(inspect_one(*row) != report for row, report in zip(prepared, reports)):
        raise ValueError("research evidence changed during memory inspection")
    if read_manifest(_safe_child(root, index_name))[1] != pin:
        raise ValueError("research memory index changed")
    records = []
    status_counts = {}
    for report in reports:
        rows = report["comparisons"]
        for row in rows:
            label = row["review_status"]
            status_counts[label] = status_counts.get(label, 0) + 1
        records.append({
            "registration_id": report["registration_id"],
            "discovery_coverage_sha256": report["discovery"]["discovery_coverage_sha256"],
            "validation_coverage_sha256": report["validation_coverage_sha256"],
            "receipt_sha256": _digest(report),
            "comparisons": rows,
            "data_review_tasks": report["discovery"]["data_review_tasks"],
        })
    return {
        "schema": "titan.fo.research-memory-report.v1",
        "status": "REBUILT_LOCAL_REVIEW_HISTORY",
        "index_sha256": pin,
        "registration_count": len(records),
        "distinct_declared_validation_sessions": len(session_keys),
        "comparison_count": sum(len(r["comparisons"]) for r in records),
        "review_status_counts": status_counts,
        "records": records,
        "independent_registration_time_verified": False,
        "actual_market_performance_verified": False,
        "automatic_learning_authorized": False,
        "strategy_promotion_authorized": False,
        "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    p.add_argument("--index", default="research-memory.json")
    p.add_argument("--index-sha256", required=True)
    a = p.parse_args(argv)
    try:
        report = inspect_research_memory(a.root, index_name=a.index, expected_sha256=a.index_sha256)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RuntimeError, RecursionError) as exc:
        print(json.dumps({"status": "BLOCKED", "failure_type": type(exc).__name__,
                          "live_trading_authorized": False, "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
