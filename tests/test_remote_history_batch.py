"""Batch preflight, aggregate accounting and failure behavior; no network."""
from dataclasses import replace
from datetime import date, datetime
import hashlib
from unittest.mock import patch

import pytest

from nexus_titan.data.remote_history_batch import audit_pinned_batch, MAX_BATCH_BYTES
from nexus_titan.data.remote_history_inspection import GitHubTextPartition, RemoteHistoryBlocked

RAW = b"NIFTY_F1,20130624,09:16,100,101,99,100,25\n"
OTHER = b"BANKNIFTY_F1,20130624,09:16,100,101,99,100,25,0\n"


def pin(path, raw, symbol="NIFTY_F1"):
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    return GitHubTextPartition("owner/repo", "a"*40, path, blob, len(raw), symbol)


A = pin("a.txt", RAW)
B = pin("b.txt", OTHER, "BANKNIFTY_F1")
TARGET = "nexus_titan.data.remote_history_batch.fetch_pinned_text"


def test_exact_budget_and_missing_oi_accounting():
    with patch(TARGET, side_effect=[RAW, OTHER]) as fetch:
        result = audit_pinned_batch((A, B), allow_network=True,
                                    session_date=date(2013, 6, 24),
                                    byte_budget=len(RAW)+len(OTHER))
    assert fetch.call_count == 2
    assert result["partition_count"] == result["selected_rows"] == 2
    assert result["payload_bytes"] == len(RAW)+len(OTHER)
    assert result["rows_with_oi"] == result["rows_missing_oi"] == 1
    assert result["status"] == "SOURCE_SHAPE_INSPECTED_ONLY"
    for field in ("cross_partition_coverage_verified", "license_verified",
                  "eligible_for_stage59", "realistic_backtest_verified",
                  "paper_order_authorized", "live_trading_authorized"):
        assert result[field] is False
    assert result["broker_orders_transmitted"] == 0


@pytest.mark.parametrize("plan,kwargs", [
    ((), {}), ([A], {}), ((A,)*9, {}), ((A, A), {}),
    ((A, replace(A, repository="OWNER/REPO")), {}),
    ((A, object()), {}), ((A, B), {"byte_budget": len(RAW)+len(OTHER)-1}),
    ((A,), {"byte_budget": True}), ((A,), {"byte_budget": 0}),
    ((A,), {"byte_budget": MAX_BATCH_BYTES+1}),
    ((A,), {"session_date": datetime(2013,6,24)}),
    ((A,), {"session_date": "2013-06-24"}),
])
def test_preflight_blocks_before_network(plan, kwargs):
    with patch(TARGET) as fetch:
        with pytest.raises(RemoteHistoryBlocked):
            audit_pinned_batch(plan, allow_network=True, **kwargs)
        fetch.assert_not_called()


@pytest.mark.parametrize("flag", [False, None, 1, "yes"])
def test_explicit_opt_in(flag):
    with patch(TARGET) as fetch:
        with pytest.raises(RemoteHistoryBlocked):
            audit_pinned_batch((A,), allow_network=flag)
        fetch.assert_not_called()


def test_later_source_failure_blocks_entire_report():
    with patch(TARGET, side_effect=[RAW, OTHER+b"x"]) as fetch:
        with pytest.raises(RemoteHistoryBlocked):
            audit_pinned_batch((A, B), allow_network=True)
        assert fetch.call_count == 2


def test_first_failure_stops_later_requests():
    with patch(TARGET, side_effect=RemoteHistoryBlocked("unavailable")) as fetch:
        with pytest.raises(RemoteHistoryBlocked):
            audit_pinned_batch((A, B), allow_network=True)
        assert fetch.call_count == 1


def test_no_selected_rows_blocks_batch():
    with patch(TARGET, return_value=RAW):
        with pytest.raises(RemoteHistoryBlocked):
            audit_pinned_batch((A,), allow_network=True, session_date=date(2013,6,25))
