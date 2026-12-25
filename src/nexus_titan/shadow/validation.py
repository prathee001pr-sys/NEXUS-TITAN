"""Deterministic, append-only evidence ledger for multi-session shadow validation.

This module records simulated observations only. It has no broker adapter and cannot
submit orders. Reconciliation compares caller-supplied snapshots; it does not certify
exchange fills, statutory charges, or live account balances.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from decimal import Context, Decimal, localcontext


def _timestamp(value: str) -> datetime:
    if type(value) is not str or not 1 <= len(value) <= 64 or not value.strip():
        raise ValueError("timestamp is required")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _money(value: float, field: str) -> float:
    if type(value) not in (int, float) or not -1e12 <= value <= 1e12 or not math.isfinite(value):
        raise ValueError(f"{field} must be finite")
    return round(float(value), 2)


@dataclass(frozen=True)
class ShadowEvent:
    session_date: str
    timestamp: str
    event_type: str
    reference: str
    payload: dict


@dataclass(frozen=True)
class Reconciliation:
    session_date: str
    expected_closing_balance: float
    observed_closing_balance: float
    balance_difference: float
    expected_event_count: int
    observed_event_count: int
    is_reconciled: bool
    status: str


class ShadowEvidenceLedger:
    """Bounded single-writer JSONL evidence log; no concurrent writer lock or external anchor."""

    _MAX_BYTES = 16 * 1024 * 1024
    _MAX_LINE = 256 * 1024

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._last_timestamp: datetime | None = None
        self._last_hash = "0" * 64
        _, self._last_hash, self._last_timestamp = self._replay()

    @staticmethod
    def _validate_event(event):
        if type(event) is not ShadowEvent or type(event.payload) is not dict:
            raise ValueError("typed shadow event and payload required")
        parsed = _timestamp(event.timestamp)
        try:
            day = date.fromisoformat(event.session_date)
        except (TypeError, ValueError) as exc:
            raise ValueError("session_date must be ISO YYYY-MM-DD") from exc
        if day.isoformat() != event.session_date or parsed.astimezone(ZoneInfo("Asia/Kolkata")).date() != day:
            raise ValueError("event timestamp must fall on the declared India session date")
        if any(type(v) is not str or not 1 <= len(v) <= 128 or v.strip() != v
               or not v.isprintable() for v in (event.event_type, event.reference)):
            raise ValueError("bounded event_type and reference are required")
        return parsed

    def _replay(self):
        events, head, previous = [], "0" * 64, None
        if self.path.is_symlink():
            raise ValueError("symlinked evidence ledger unsupported")
        if not self.path.exists():
            return events, head, previous
        if not self.path.is_file() or self.path.stat().st_size > self._MAX_BYTES:
            raise ValueError("invalid or oversized evidence ledger")
        with self.path.open("rb") as stream:
            total = 0
            while True:
                raw = stream.readline(self._MAX_LINE + 1)
                if not raw:
                    break
                total += len(raw)
                if total > self._MAX_BYTES or len(raw) > self._MAX_LINE or not raw.endswith(b"\n"):
                    raise ValueError("oversized or incomplete evidence record")
                try:
                    record = json.loads(raw)
                    if type(record) is not dict or set(record) != {"record_hash", "previous_hash", "event"}:
                        raise ValueError("invalid evidence record")
                    digest = record.pop("record_hash")
                    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
                    if hashlib.sha256(canonical.encode()).hexdigest() != digest:
                        raise ValueError("evidence ledger hash verification failed")
                    if record["previous_hash"] != head:
                        raise ValueError("evidence ledger chain verification failed")
                    event = ShadowEvent(**record["event"])
                    parsed = self._validate_event(event)
                except (TypeError, KeyError, RecursionError, OverflowError) as exc:
                    raise ValueError("invalid evidence record") from exc
                if previous is not None and parsed < previous:
                    raise ValueError("evidence timestamps must be monotonic")
                events.append(event)
                head, previous = digest, parsed
        return events, head, previous

    def _checked_replay(self):
        events, head, previous = self._replay()
        if head != self._last_hash or previous != self._last_timestamp:
            raise ValueError("evidence ledger changed since open; reopen and inspect before continuing")
        return events

    def append(self, event: ShadowEvent) -> str:
        self._checked_replay()
        parsed = self._validate_event(event)
        if self._last_timestamp and parsed < self._last_timestamp:
            raise ValueError("event timestamps must be monotonic")
        record = {"previous_hash": self._last_hash, "event": asdict(event)}
        canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        raw = (json.dumps({**record, "record_hash": digest}, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
        current_size = self.path.stat().st_size if self.path.exists() else 0
        if len(raw) > self._MAX_LINE or current_size + len(raw) > self._MAX_BYTES:
            raise ValueError("evidence ledger capacity exceeded")
        with self.path.open("ab") as stream:
            stream.write(raw)
        self._last_hash, self._last_timestamp = digest, parsed
        return digest

    def events(self, session_date: str | None = None) -> tuple[ShadowEvent, ...]:
        return tuple(event for event in self._checked_replay()
                     if session_date is None or event.session_date == session_date)


def reconcile_session(
    *, session_date: str, opening_balance: float, closing_balance: float,
    realized_pnl: float, fees: float, expected_event_count: int,
    observed_event_count: int, tolerance: float = 0.01,
) -> Reconciliation:
    """Reconcile a virtual session using closing = opening + realized P&L - fees."""
    opening = _money(opening_balance, "opening_balance")
    closing = _money(closing_balance, "closing_balance")
    pnl = _money(realized_pnl, "realized_pnl")
    charges = _money(fees, "fees")
    tol = _money(tolerance, "tolerance")
    if not isinstance(session_date, str):
        raise ValueError("session_date must be ISO YYYY-MM-DD")
    try:
        date.fromisoformat(session_date)
    except ValueError as exc:
        raise ValueError("session_date must be ISO YYYY-MM-DD") from exc
    if (any(type(v) is not int or not 0 <= v <= 1_000_000
           for v in (expected_event_count, observed_event_count))
            or type(tolerance) not in (int, float) or not 0 <= tolerance <= 0.01
            or min(opening, closing, charges) < 0 or fees < 0
            or opening_balance < 0 or closing_balance < 0):
        raise ValueError("invalid balances, fees, counts or tolerance")
    with localcontext(Context(prec=40)):
        expected = float(Decimal(str(opening)) + Decimal(str(pnl)) - Decimal(str(charges)))
        difference = float(Decimal(str(closing)) - Decimal(str(expected)))
    balanced = abs(difference) <= tol and expected_event_count == observed_event_count
    return Reconciliation(
        session_date=session_date, expected_closing_balance=expected,
        observed_closing_balance=closing, balance_difference=difference,
        expected_event_count=expected_event_count, observed_event_count=observed_event_count,
        is_reconciled=balanced, status="RECONCILED" if balanced else "REVIEW_REQUIRED",
    )


def evaluate_shadow_readiness(
    *, session_count: int, reconciled_sessions: int, closed_trades: int,
    data_provenance_verified: bool, execution_calibration_verified: bool,
    minimum_sessions: int = 20, minimum_trades: int = 30,
) -> dict:
    """Evidence gate only; it never promotes strategies or enables live trading."""
    values = (session_count, reconciled_sessions, closed_trades, minimum_sessions, minimum_trades)
    if (any(type(v) is not int or not 0 <= v <= 1_000_000 for v in values)
            or not 1 <= minimum_sessions or not 1 <= minimum_trades
            or reconciled_sessions > session_count
            or type(data_provenance_verified) is not bool
            or type(execution_calibration_verified) is not bool):
        raise ValueError("invalid counts, thresholds or evidence flags")
    checks = {
        "minimum_sessions": session_count >= minimum_sessions,
        "all_sessions_reconciled": reconciled_sessions == session_count,
        "minimum_closed_trades": closed_trades >= minimum_trades,
        "licensed_data_provenance": bool(data_provenance_verified),
        "execution_calibration": bool(execution_calibration_verified),
    }
    return {
        "eligible_for_human_review": all(checks.values()),
        "checks": checks,
        "failed_checks": [name for name, passed in checks.items() if not passed],
        "strategy_promotion": "NOT_AUTOMATIC",
        "live_trading": "DISABLED",
    }
