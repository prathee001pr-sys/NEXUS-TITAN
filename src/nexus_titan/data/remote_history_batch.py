"""Bounded, fail-closed batch structural inspection of pinned GitHub text files.

This is not a data entitlement, normalized candle feed or trading integration.
Only one partition is held by this loop at a time; no dataset is persisted.
"""
from __future__ import annotations

from datetime import date

from nexus_titan.data.remote_history_inspection import (
    GitHubTextPartition, RemoteHistoryBlocked, audit_text_partition,
    fetch_pinned_text,
)

MAX_BATCH_FILES = 8
MAX_BATCH_BYTES = 16 * 1024 * 1024


def audit_pinned_batch(partitions, *, session_date=None, allow_network=False,
                       byte_budget=MAX_BATCH_BYTES):
    """Preflight the whole plan before network I/O; return only complete audits.

    The byte budget is the aggregate expected payload, not a wall-clock or
    total wire-byte guarantee. Each underlying request has its own bounds.
    A failed later partition raises, so no partial success is returned.
    """
    if allow_network is not True:
        raise RemoteHistoryBlocked("Explicit read-only network opt-in required")
    if type(partitions) is not tuple or not 1 <= len(partitions) <= MAX_BATCH_FILES:
        raise RemoteHistoryBlocked("Bounded immutable partition tuple required")
    if type(byte_budget) is not int or not 1 <= byte_budget <= MAX_BATCH_BYTES:
        raise RemoteHistoryBlocked("Invalid aggregate byte budget")
    if session_date is not None and type(session_date) is not date:
        raise RemoteHistoryBlocked("Invalid date filter")
    seen = set()
    total = 0
    for spec in partitions:
        if type(spec) is not GitHubTextPartition:
            raise RemoteHistoryBlocked("Typed partition required")
        spec.__post_init__()
        key = (spec.repository.lower(), spec.revision, spec.path)
        if key in seen:
            raise RemoteHistoryBlocked("Duplicate partition identity")
        seen.add(key)
        total += spec.byte_count
        if total > byte_budget:
            raise RemoteHistoryBlocked("Aggregate payload budget exceeded")

    reports = []
    for spec in partitions:
        raw = fetch_pinned_text(spec, allow_network=True)
        report = audit_text_partition(spec, raw, session_date=session_date)
        del raw
        reports.append(report)

    return {
        "schema": "titan.remote-history.batch-audit.v1",
        "status": "SOURCE_SHAPE_INSPECTED_ONLY",
        "partition_count": len(reports),
        "payload_bytes": total,
        "payload_byte_budget": byte_budget,
        "session_date": session_date.isoformat() if session_date else None,
        "source_rows": sum(r["source_rows"] for r in reports),
        "selected_rows": sum(r["selected_rows"] for r in reports),
        "rows_missing_oi": sum(r["rows_missing_oi"] for r in reports),
        "rows_with_oi": sum(r["rows_with_oi"] for r in reports),
        "rows_with_volume": sum(r["rows_with_volume"] for r in reports),
        "rows_missing_volume": sum(r["rows_missing_volume"] for r in reports),
        "partitions": reports,
        "cross_partition_coverage_verified": False,
        "license_verified": False,
        "eligible_for_stage59": False,
        "realistic_backtest_verified": False,
        "paper_order_authorized": False,
        "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }
