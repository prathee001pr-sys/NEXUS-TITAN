"""Synthetic recovery, feed and shadow evidence regressions; no trading authority."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import runpy

import pytest

from nexus_titan.operations.health import HealthMonitor
from nexus_titan.data.ohlcv import CandleQuery, OHLCVCandle
from nexus_titan.data.service import MarketDataService, MarketDataSourceContractError
from nexus_titan.shadow.validation import ShadowEvent, ShadowEvidenceLedger, reconcile_session, evaluate_shadow_readiness
from nexus_titan.research.stage61_evidence_scorecard import inspect_stage61_fo_evidence
from scripts.run_stage61_fo_evidence_smoke import _inputs

AT = datetime(2026, 11, 2, 4, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("stamp", [AT, AT-timedelta(seconds=1), "", False])
def test_old_or_invalid_heartbeat_does_not_clear_failure(stamp):
    monitor = HealthMonitor()
    monitor.heartbeat("feed", AT)
    monitor.record_failure("feed", "TimeoutError")
    with pytest.raises(ValueError):
        monitor.heartbeat("feed", stamp)
    assert monitor.evaluate(now=AT+timedelta(seconds=1)).components[0].consecutive_failures == 1


def test_new_heartbeat_recovers_only_local_health():
    monitor = HealthMonitor()
    assert monitor.evaluate(now=AT).status == "UNKNOWN"
    monitor.heartbeat("feed", AT)
    for _ in range(3):
        monitor.record_failure("feed", "TimeoutError")
    assert monitor.evaluate(now=AT).status == "CRITICAL"
    monitor.heartbeat("feed", AT+timedelta(seconds=1))
    assert monitor.evaluate(now=AT+timedelta(seconds=2)).status == "HEALTHY"
    assert monitor.evaluate(now=AT).status == "CRITICAL"
    assert monitor.evaluate(now=AT, components=[]).status == "UNKNOWN"


@pytest.mark.parametrize("value", [True, float("inf"), float("nan"), 10**1000])
def test_invalid_health_threshold(value):
    with pytest.raises(ValueError):
        HealthMonitor(stale_after_seconds=value)


class Source:
    def __init__(self, rows):
        self.rows = rows
    def fetch_candles(self, query):
        return self.rows


def candle(stamp, source="fixture"):
    return OHLCVCandle("NIFTY", "1m", stamp, 100, 105, 95, 102, 100, source)


@pytest.mark.parametrize("rows", [
    (candle(AT), candle(AT+timedelta(seconds=30))),
    (candle(AT), candle(AT+timedelta(minutes=1), "other")),
])
def test_completed_feed_rejects_overlaps_and_mixed_sources(rows):
    q = CandleQuery("NIFTY", "1m", AT, AT+timedelta(minutes=3))
    with pytest.raises(MarketDataSourceContractError):
        MarketDataService(Source(rows)).fetch_validated(q, completed_as_of=AT+timedelta(minutes=3))


def event(minutes=0, **kw):
    stamp = AT + timedelta(minutes=minutes)
    data = dict(session_date="2026-11-02", timestamp=stamp.isoformat(),
                event_type="OBSERVATION", reference="R", payload={"amount": 1})
    data.update(kw)
    return ShadowEvent(**data)


def test_same_instance_detects_tampering_on_read_and_append(tmp_path):
    path = tmp_path/"e.jsonl"
    ledger = ShadowEvidenceLedger(path)
    ledger.append(event())
    row = json.loads(path.read_text())
    row["event"]["payload"]["amount"] = 2
    path.write_text(json.dumps(row)+"\n")
    with pytest.raises(ValueError, match="hash verification"):
        ledger.events()
    with pytest.raises(ValueError, match="hash verification"):
        ledger.append(event(1))


def test_stale_writer_and_truncated_tail_rejected(tmp_path):
    path = tmp_path/"e.jsonl"
    first = ShadowEvidenceLedger(path)
    second = ShadowEvidenceLedger(path)
    first.append(event())
    with pytest.raises(ValueError, match="changed since open"):
        second.append(event(1))
    reopened = ShadowEvidenceLedger(path)
    reopened.append(event(1))
    assert len(reopened.events()) == 2
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ValueError, match="incomplete"):
        ShadowEvidenceLedger(path)


@pytest.mark.parametrize("kw", [
    {"session_date": "20261102"}, {"reference": " R"}, {"event_type": "A\n"},
    {"payload": []}, {"payload": {"x": float("nan")}}, {"payload": {"x": "a"*270000}},
])
def test_invalid_shadow_event_never_written(tmp_path, kw):
    path = tmp_path/"e.jsonl"
    ledger = ShadowEvidenceLedger(path)
    with pytest.raises(ValueError):
        ledger.append(event(**kw))
    assert not path.exists()


@pytest.mark.parametrize("change", [
    {"fees": -1}, {"fees": -0.001}, {"opening_balance": -1}, {"closing_balance": -1},
    {"tolerance": .02}, {"tolerance": -.001}, {"observed_event_count": True},
])
def test_invalid_session_accounting_rejected(change):
    args = dict(session_date="2026-11-02", opening_balance=100, closing_balance=109,
                realized_pnl=10, fees=1, expected_event_count=2, observed_event_count=2)
    args.update(change)
    with pytest.raises(ValueError):
        reconcile_session(**args)


@pytest.mark.parametrize("change", [
    {"minimum_sessions": 0}, {"minimum_trades": 0}, {"reconciled_sessions": 21},
    {"data_provenance_verified": "yes"}, {"execution_calibration_verified": 1},
])
def test_readiness_never_coerces_flags_or_zero_thresholds(change):
    args = dict(session_count=20, reconciled_sessions=20, closed_trades=30,
                data_provenance_verified=True, execution_calibration_verified=True)
    args.update(change)
    with pytest.raises(ValueError):
        evaluate_shadow_readiness(**args)


@pytest.mark.parametrize("change", [
    {"requested_lots": 0}, {"observed_snapshots": 101},
    {"signed_mid_shortfall": 10**1000},
    {"schedule_version": "wrong-version"},
])
def test_forged_stress_metadata_is_conflict(tmp_path, change):
    h, o, e = _inputs(tmp_path)
    r = inspect_stage61_fo_evidence(h, o, execution=replace(e, **change))
    assert not r.local_inputs_structurally_consistent
    assert not r.live_trading_enabled and not r.strategy_promotion_authorized


def test_forged_fragment_status_is_conflict(tmp_path):
    h, o, e = _inputs(tmp_path)
    bad = replace(e.fragments[0], status="UNFILLED")
    r = inspect_stage61_fo_evidence(h, o, execution=replace(e, fragments=(bad, *e.fragments[1:])))
    assert not r.local_inputs_structurally_consistent
    assert not r.live_trading_enabled
