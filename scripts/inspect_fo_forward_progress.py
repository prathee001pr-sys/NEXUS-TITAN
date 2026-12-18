"""Private forward-session evidence inventory; never an execution or release gate."""
from __future__ import annotations

import argparse
from datetime import datetime, time, timedelta, timezone
import hmac
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from nexus_titan.data.fo_manifest import aware_time, iso_date, require_fields
from scripts.compare_fo_reference import _pinned, _sha, _scope
from scripts.compare_prepared_fo_reference import _document_digest

IST = timezone(timedelta(hours=5, minutes=30))
PLAN = "titan.fo.forward-session-plan.v1"
INDEX = "titan.fo.forward-session-index.v1"
DAY = "titan.fo.forward-session-claim.v1"
REPORT = "titan.fo.forward-session-progress.v1"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
MAX_SESSIONS = 366
NO_TRADE = ("NO_SIGNAL", "RISK_VETO", "DATA_UNAVAILABLE", "OPERATOR_PAUSED")
FIELDS = ("schema", "plan_sha256", "session_date", "underlying", "observed_at",
          "source_class", "source_document_sha256", "outcome", "no_trade_reason",
          "opening_cash_paise", "closing_cash_paise", "gross_pnl_paise",
          "fees_paise", "closed_trades", "risk_breaches", "unresolved_orders",
          "unvalued_positions")


def _number(value, low=0, high=10**15):
    if type(value) is not int or not low <= value <= high:
        raise ValueError("bounded exact integer required")
    return value


def _clock(raw):
    if type(raw) is not str or re.fullmatch(r"[0-9]{2}:[0-9]{2}", raw) is None:
        raise ValueError("HH:MM local clock required")
    return time.fromisoformat(raw)


def _load_plan(root, pin):
    plan = _pinned(root / "forward-plan.json", pin)
    require_fields(plan, ("schema", "trial_id", "strategy_sha256", "underlying",
                         "declared_at", "starting_cash_paise", "sessions"))
    if (plan["schema"] != PLAN or type(plan["trial_id"]) is not str
            or ID.fullmatch(plan["trial_id"]) is None
            or plan["underlying"] not in ("NIFTY", "BANKNIFTY")):
        raise ValueError("invalid forward plan")
    _sha(plan["strategy_sha256"])
    starting = _number(plan["starting_cash_paise"], 1)
    sessions = plan["sessions"]
    if type(sessions) is not list or not 1 <= len(sessions) <= MAX_SESSIONS:
        raise ValueError("bounded explicit session schedule required")
    schedule = {}
    last = None
    for row in sessions:
        require_fields(row, ("session_date", "opens_ist", "closes_ist"))
        day = iso_date(row["session_date"])
        opening, closing = _clock(row["opens_ist"]), _clock(row["closes_ist"])
        if opening >= closing or (last is not None and day <= last):
            raise ValueError("ordered nonoverlapping session dates required")
        schedule[day] = (datetime.combine(day, opening, IST), datetime.combine(day, closing, IST))
        last = day
    first = next(iter(schedule))
    if (last - first).days > 365 or aware_time(plan["declared_at"]) >= schedule[first][0]:
        raise ValueError("declaration must precede first scheduled open")
    return plan, schedule, starting


def _load_index(root, pin, plan_pin, schedule, *, filename="forward-index.json"):
    if filename not in ("forward-index.json", "forward-previous-index.json"):
        raise ValueError("unsupported index filename")
    index = _pinned(root / filename, pin)
    require_fields(index, ("schema", "plan_sha256", "records"))
    records = index["records"]
    if (index["schema"] != INDEX or index["plan_sha256"] != plan_pin
            or type(records) is not list or len(records) > len(schedule)):
        raise ValueError("invalid index scope")
    seen = {pin, plan_pin}
    rows = {}
    last = None
    for row in records:
        require_fields(row, ("session_date", "record_sha256"))
        day, digest = iso_date(row["session_date"]), _sha(row["record_sha256"])
        if day not in schedule or (last is not None and day <= last) or digest in seen:
            raise ValueError("duplicate, unordered or unplanned record")
        rows[day] = digest
        last = day
        seen.add(digest)
    return rows, seen


def _claim(root, day, pin, plan, plan_pin, close, as_of, seen):
    folder = root / day.isoformat()
    row = _pinned(folder / "claim.json", pin)
    require_fields(row, FIELDS, ("replay_evidence_sha256",))
    observed = aware_time(row["observed_at"])
    if (row["schema"] != DAY or row["plan_sha256"] != plan_pin
            or row["session_date"] != day.isoformat() or row["underlying"] != plan["underlying"]
            or row["source_class"] not in ("FABRICATED_QA", "OPERATOR_DECLARED_PAPER")
            or observed.astimezone(IST).date() != day or not close <= observed <= as_of):
        raise ValueError("claim scope or observation timing mismatch")
    source = _sha(row["source_document_sha256"])
    if source in seen or not hmac.compare_digest(_document_digest(folder / "source.bin"), source):
        raise ValueError("duplicate or changed session evidence")
    seen.add(source)
    opening, closing = (_number(row[k]) for k in ("opening_cash_paise", "closing_cash_paise"))
    gross = _number(row["gross_pnl_paise"], -10**15)
    fees = _number(row["fees_paise"])
    trades, breaches, unresolved, unvalued = (
        _number(row[k], high=100000) for k in
        ("closed_trades", "risk_breaches", "unresolved_orders", "unvalued_positions"))
    if row["outcome"] == "TRADED":
        if trades == 0 or row["no_trade_reason"] is not None:
            raise ValueError("invalid traded-day declaration")
    elif row["outcome"] == "NO_TRADE":
        if (row["no_trade_reason"] not in NO_TRADE or trades or gross or fees
                or "replay_evidence_sha256" in row):
            raise ValueError("invalid no-trade declaration")
    else:
        raise ValueError("unknown session outcome")
    if closing != opening + gross - fees:
        raise ValueError("session cash arithmetic mismatch")
    return {"session_date": day.isoformat(), "outcome": row["outcome"],
            **({"replay_evidence_sha256": _sha(row["replay_evidence_sha256"])}
               if "replay_evidence_sha256" in row else {}),
            "source_class": row["source_class"], "no_trade_reason": row["no_trade_reason"],
            "opening_cash_paise": opening, "closing_cash_paise": closing,
            "claimed_net_pnl_paise": gross - fees, "fees_paise": fees, "closed_trades": trades,
            "risk_breaches": breaches, "unresolved_orders": unresolved, "unvalued_positions": unvalued,
            "record_sha256": pin, "source_document_sha256": source}


def inspect_progress(root, *, plan_sha256, index_sha256, as_of, _index_filename="forward-index.json"):
    """Read a pinned plan/index and daily evidence without trusting time or provenance."""
    root = Path(root)
    if not root.is_dir() or any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError("existing nonlinked private root required")
    root = root.resolve(strict=True)
    now = aware_time(as_of)
    plan, schedule, starting = _load_plan(root, plan_sha256)
    if now < aware_time(plan["declared_at"]):
        raise ValueError("inspection precedes plan declaration")
    pins, seen = _load_index(root, index_sha256, plan_sha256, schedule, filename=_index_filename)
    claims = {day: _claim(root, day, pin, plan, plan_sha256, schedule[day][1], now, seen)
              for day, pin in pins.items()}
    source_classes = {row["source_class"] for row in claims.values()}
    if len(source_classes) > 1:
        raise ValueError("Mixed source classes require separate forward trials")
    source_class = next(iter(source_classes), None)
    days = []
    missing, pending = [], []
    prefix = True
    prior = starting
    peak = starting
    maximum_dd = 0
    prefix_count = 0
    net = 0
    for day, (_, close) in schedule.items():
        label = day.isoformat()
        if day not in claims:
            state = "MISSING_DUE" if close <= now else "NOT_DUE"
            (missing if state == "MISSING_DUE" else pending).append(label)
            days.append({"session_date": label, "status": state})
            prefix = False
            continue
        row = claims[day]
        unsafe = (row["no_trade_reason"] == "DATA_UNAVAILABLE" or
                  any(row[k] for k in ("risk_breaches", "unresolved_orders", "unvalued_positions")))
        continuity = None
        if prefix:
            continuity = row["opening_cash_paise"] == prior
            if not continuity:
                raise ValueError("contiguous session opening cash mismatch")
            if unsafe:
                prefix = False
            else:
                prior = row["closing_cash_paise"]
                peak = max(peak, prior)
                maximum_dd = max(maximum_dd, ((peak-prior)*10000+peak-1)//peak)
                net += row["claimed_net_pnl_paise"]
                prefix_count += 1
        days.append({**row, "status": "REVIEW_REQUIRED" if unsafe else "RECORDED_UNVERIFIED",
                     "cash_continuity_checked": continuity})
    # Re-read the same pins and evidence after inspection. No claim of filesystem lock.
    _pinned(root / "forward-plan.json", plan_sha256)
    _pinned(root / _index_filename, index_sha256)
    for day, row in claims.items():
        _pinned(root / day.isoformat() / "claim.json", row["record_sha256"])
        if not hmac.compare_digest(_document_digest(root / day.isoformat() / "source.bin"),
                                   row["source_document_sha256"]):
            raise ValueError("session document changed during inspection")
    review = sum(row["status"] == "REVIEW_REQUIRED" for row in days)
    due = len(schedule) - len(pending)
    return {**_scope(), "schema": REPORT, "status": (
                "REVIEW_REQUIRED" if review or missing else
                "IN_PROGRESS_UNVERIFIED" if pending else "ALL_DECLARED_SESSIONS_RECORDED_UNVERIFIED"),
            "plan_sha256": plan_sha256, "index_sha256": index_sha256,
            "underlying": plan["underlying"], "scheduled_sessions": len(schedule),
            "source_class": source_class, "source_class_authenticated": False,
            "due_sessions": due, "recorded_sessions": len(claims), "missing_due_dates": missing,
            "not_due_dates": pending, "review_required_sessions": review,
            "contiguous_flat_clean_sessions": prefix_count,
            "contiguous_claimed_net_pnl_paise": net if prefix_count else None,
            "contiguous_claimed_ending_cash_paise": prior if prefix_count else None,
            "contiguous_claimed_max_day_close_drawdown_bps": maximum_dd if prefix_count else None,
            "sessions": days, "calendar_authenticated": False, "as_of_authenticated": False,
            "prospective_registration_authenticated": False, "document_authenticity_verified": False,
            "forward_paper_performance_verified": False, "strategy_promotion_authorized": False}


def inspect_extension(root, *, plan_sha256, index_sha256, as_of,
                      previous_index_sha256, previous_as_of):
    """Verify a strict append-only extension of an explicitly pinned local index."""
    earlier, later = aware_time(previous_as_of), aware_time(as_of)
    if earlier >= later:
        raise ValueError("inspection time must advance")
    previous = inspect_progress(root, plan_sha256=plan_sha256,
                                index_sha256=previous_index_sha256,
                                as_of=previous_as_of,
                                _index_filename="forward-previous-index.json")
    current = inspect_progress(root, plan_sha256=plan_sha256,
                               index_sha256=index_sha256, as_of=as_of)
    root = Path(root).resolve(strict=True)
    plan, schedule, _ = _load_plan(root, plan_sha256)
    old, _ = _load_index(root, previous_index_sha256, plan_sha256, schedule,
                         filename="forward-previous-index.json")
    new, _ = _load_index(root, index_sha256, plan_sha256, schedule)
    old_rows, new_rows = list(old.items()), list(new.items())
    if new_rows[:len(old_rows)] != old_rows:
        raise ValueError("previous index is not an unchanged prefix")
    appended = []
    for day, pin in new_rows[len(old_rows):]:
        claim = _pinned(root / day.isoformat() / "claim.json", pin)
        if aware_time(claim["observed_at"]) <= earlier:
            raise ValueError("new claim predates or equals previous inspection")
        appended.append(day.isoformat())
    # Repeat evidence inspection; a digest is not trusted chronology or a lock.
    if (previous != inspect_progress(root, plan_sha256=plan_sha256,
                                     index_sha256=previous_index_sha256,
                                     as_of=previous_as_of,
                                     _index_filename="forward-previous-index.json")
            or current != inspect_progress(root, plan_sha256=plan_sha256,
                                           index_sha256=index_sha256, as_of=as_of)):
        raise ValueError("forward evidence changed during extension verification")
    current["index_extension"] = {
        "schema": "titan.fo.forward-index-extension.v1",
        "previous_index_sha256": previous_index_sha256,
        "previous_claimed_as_of": earlier.isoformat(),
        "current_claimed_as_of": later.isoformat(),
        "previous_recorded_sessions": len(old_rows),
        "appended_sessions": len(appended),
        "appended_dates": appended,
        "previous_records_unchanged": True,
        "previous_due_missing_dates": previous["missing_due_dates"],
        "independent_chronology_verified": False,
        "forward_paper_performance_verified": False,
        "strategy_promotion_authorized": False,
        "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }
    return current


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--plan-sha256", required=True)
    p.add_argument("--index-sha256", required=True)
    p.add_argument("--as-of", required=True, help="explicit operator-claimed timezone-aware instant")
    p.add_argument("--previous-index-sha256", help="pin of forward-previous-index.json")
    p.add_argument("--previous-as-of", help="earlier operator-claimed inspection instant")
    a = p.parse_args(argv)
    try:
        if (a.previous_index_sha256 is None) != (a.previous_as_of is None):
            raise ValueError("both previous inspection arguments required")
        kwargs = dict(plan_sha256=a.plan_sha256, index_sha256=a.index_sha256, as_of=a.as_of)
        if a.previous_index_sha256 is None:
            result = inspect_progress(a.root, **kwargs)
        else:
            result = inspect_extension(a.root, **kwargs,
                previous_index_sha256=a.previous_index_sha256, previous_as_of=a.previous_as_of)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError, RuntimeError):
        print(json.dumps({**_scope(), "schema": REPORT, "status": "BLOCKED",
                          "forward_paper_performance_verified": False,
                          "strategy_promotion_authorized": False}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 3 if result["status"] == "REVIEW_REQUIRED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
