"""Verify a pinned manifest of independent prepared F&O replay cases.

One selected case per underlying/date, no account carry, no strategy search.
A rejected case invalidates the complete batch receipt. Private local only.
"""
from __future__ import annotations

import argparse
from datetime import timedelta, timezone
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
import hashlib
import hmac
import json
from pathlib import Path
import re
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"src"))

from nexus_titan.data.fo_manifest import read_manifest, require_fields, iso_date, aware_time
from scripts.verify_prepared_fo_replay import preparation_source_class, run_prepared_replay

MAX_CASES=12
SHA=re.compile(r"[0-9a-f]{64}")
NAME=re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
IST=timezone(timedelta(hours=5,minutes=30))


def _digest(v):
    return type(v) is str and SHA.fullmatch(v) is not None


def _checked_root(path):
    path=Path(path)
    if not path.is_dir() or any(p.is_symlink() for p in (path,*path.parents)):
        raise ValueError("Existing nonlinked private root required")
    return path.resolve(strict=True)


def _int(value,*,nonnegative=False):
    if type(value) is not int or abs(value)>10**18 or (nonnegative and value<0):
        raise ValueError("Bounded integer replay accounting required")
    return value


def _load_plan(root,expected_manifest_sha256, *, include_source_classes=False):
    if not _digest(expected_manifest_sha256):
        raise ValueError("Explicit batch manifest digest required")
    path=root/"batch.json"
    if path.is_symlink():
        raise ValueError("Linked manifest blocked")
    plan,digest=read_manifest(path)
    if not hmac.compare_digest(digest,expected_manifest_sha256):
        raise ValueError("Batch manifest digest mismatch")
    require_fields(plan,("schema","cases"))
    cases=plan["cases"]
    if (plan["schema"]!="titan.fo.independent-replay-batch.v1"
            or type(cases) is not list or not 1<=len(cases)<=MAX_CASES):
        raise ValueError("Bounded independent replay batch required")
    seen_names=set()
    seen_digests=set()
    seen_dates=set()
    last=None
    prepared=[]
    for case in cases:
        require_fields(case,("folder","evidence_sha256","session_date","underlying"))
        name,ev,underlying=(case[k] for k in ("folder","evidence_sha256","underlying"))
        day=iso_date(case["session_date"])
        identity=(day,underlying)
        if (type(name) is not str or not NAME.fullmatch(name) or not _digest(ev)
                or underlying not in ("NIFTY","BANKNIFTY")
                or name.casefold() in seen_names or ev in seen_digests
                or identity in seen_dates or (last is not None and identity<=last)):
            raise ValueError("Invalid, duplicate or unordered replay case")
        seen_names.add(name.casefold())
        seen_digests.add(ev)
        seen_dates.add(identity)
        last=identity
        bundle=_checked_root(root/name)
        if bundle.parent!=root:
            raise ValueError("Private case must be direct child")
        evidence_path=bundle/"preparation-evidence.json"
        if evidence_path.is_symlink():
            raise ValueError("Linked evidence blocked")
        evidence,actual=read_manifest(evidence_path)
        if not hmac.compare_digest(actual,ev):
            raise ValueError("Case evidence digest mismatch")
        audit=evidence.get("source_audit")
        if (type(audit) is not dict or audit.get("session_date")!=day.isoformat()
                or audit.get("underlying")!=underlying):
            raise ValueError("Declared case identity mismatch")
        entry = (day, underlying, bundle, ev)
        prepared.append((*entry, preparation_source_class(evidence)) if include_source_classes else entry)
    return prepared,digest


def _validate_leg_identity(leg, day, lot):
    """Independently verify quantity, status, and causal timestamp identities."""
    requested = _int(leg["requested_units"], nonnegative=True)
    filled = _int(leg["filled_units"], nonnegative=True)
    unfilled = _int(leg["unfilled_units"], nonnegative=True)
    observed = aware_time(leg["observed_at"])
    depth = aware_time(leg["depth_as_of"])
    closed = aware_time(leg["futures_closed_at"])
    if (lot <= 0 or requested <= 0 or filled > requested
            or requested != filled + unfilled
            or leg["status"] != ("UNFILLED" if filled == 0 else "FILLED" if unfilled == 0 else "PARTIAL")
            or any(n % lot for n in (requested, filled, unfilled))
            or not _digest(leg["snapshot_sha256"])
            or observed.astimezone(IST).date() != day
            or not closed <= depth <= observed
            or closed.astimezone(IST).date() != day):
        raise ValueError("Replay leg identity mismatch")
    return observed, depth


def _case_report(result,day,underlying,digest):
    if (type(result) is not dict
            or result.get("status")!="OFFLINE_RESEARCH_REPLAY_ONLY"
            or result.get("preparation_evidence_sha256")!=digest
            or type(result.get("verified_input_count")) is not int
            or result["verified_input_count"]!=8
            or any(result.get(k) is not False for k in (
                "license_verified","real_market_performance_verified",
                "paper_order_authorized","live_trading_authorized"))
            or type(result.get("broker_orders_transmitted")) is not int
            or result["broker_orders_transmitted"]!=0):
        raise ValueError("Case verification scope mismatch")
    q=result["quote_replay"]
    if (q.get("underlying")!=underlying or q.get("option_type") not in ("CE","PE")
            or any(q.get(k) is not False for k in (
                "market_depth_authenticated","broker_costs_reconciled","actual_fills_verified",
                "strategy_performance_verified","paper_order_authorized","live_trading_authorized"))
            or type(q.get("broker_orders_transmitted")) is not int or q["broker_orders_transmitted"]!=0):
        raise ValueError("Replay scope mismatch")
    entry,exit_leg=q["entry"],q["exit"]
    if aware_time(entry["observed_at"]).astimezone(IST).date()!=day:
        raise ValueError("Entry date mismatch")
    if exit_leg is not None and aware_time(exit_leg["observed_at"]).astimezone(IST).date()!=day:
        raise ValueError("Exit date mismatch")
    bought=_int(entry["filled_units"],nonnegative=True)
    sold=_int(exit_leg["filled_units"],nonnegative=True) if exit_leg is not None else 0
    requested=_int(entry["requested_units"],nonnegative=True)
    lot=_int(q["lot_size"],nonnegative=True)
    remain=_int(q["remaining_units"],nonnegative=True)
    basis=_int(q["remaining_cost_basis_paise"],nonnegative=True)
    start=_int(q["starting_cash_paise"],nonnegative=True)
    end=_int(q["ending_cash_paise"],nonnegative=True)
    fees=_int(q["estimated_fees_paise"],nonnegative=True)
    actual=q["realized_net_pnl_paise"]
    realized=_int(actual) if actual is not None else 0
    closed=q["closed_trade_net_pnl_paise"]
    status="NO_ENTRY_FILL" if bought==0 else "OPEN_POSITION" if remain else "POSITION_CLOSED"
    if (not 0<start or not 0<lot or not 0<requested or not 0<=sold<=bought<=requested
            or any(n%lot for n in (requested,bought,sold,remain))
            or remain!=bought-sold or (remain==0 and basis!=0)
            or (remain>0 and basis<=0) or (bought==0)!=(exit_leg is None)
            or (sold==0)!=(actual is None)
            or end+basis!=start+realized or q["status"]!=status
            or (status=="POSITION_CLOSED" and (_int(closed)!=realized))
            or (status!="POSITION_CLOSED" and closed is not None)):
        raise ValueError("Independent replay conservation mismatch")
    # Independently reconcile the legs as well as the aggregate balance.
    entry_observed, _ = _validate_leg_identity(entry, day, lot)
    if exit_leg is not None:
        exit_observed, exit_depth = _validate_leg_identity(exit_leg, day, lot)
        if (exit_observed <= entry_observed or exit_depth <= entry_observed
                or exit_leg["snapshot_sha256"] == entry["snapshot_sha256"]):
            raise ValueError("Replay leg identity mismatch")
    entry_notional=_int(entry["notional_paise"],nonnegative=True)
    entry_fee=_int(entry["fees_paise"],nonnegative=True)
    entry_debit=entry_notional+entry_fee
    exit_notional=_int(exit_leg["notional_paise"],nonnegative=True) if exit_leg else 0
    exit_fee=_int(exit_leg["fees_paise"],nonnegative=True) if exit_leg else 0
    closed_basis=entry_debit*sold//bought if bought else 0
    if (fees!=entry_fee+exit_fee or basis!=entry_debit-closed_basis
            or (bought==0 and entry_debit!=0) or (bought>0 and entry_notional<=0)
            or (sold==0 and (exit_notional or exit_fee)) or (sold>0 and exit_notional<=0)
            or _int(entry["cash_after_paise"],nonnegative=True)!=start-entry_debit
            or _int(entry["inventory_after_units"],nonnegative=True)!=bought
            or realized!=exit_notional-exit_fee-closed_basis
            or (exit_leg is not None and (
                _int(exit_leg["cash_after_paise"],nonnegative=True)!=end
                or _int(exit_leg["inventory_after_units"],nonnegative=True)!=remain
                or _int(exit_leg["requested_units"],nonnegative=True)!=bought))):
        raise ValueError("Independent replay leg conservation mismatch")
    return {
        "session_date":day.isoformat(),"underlying":underlying,
        "option_type":q["option_type"],"status":status,
        "evidence_sha256":digest,"entry_requested_units":requested,
        "entry_filled_units":bought,"exit_filled_units":sold,
        "remaining_units":remain,"remaining_cost_basis_paise":basis,
        "starting_cash_paise":start,"ending_cash_paise":end,
        "realized_net_pnl_paise":actual,"closed_trade_net_pnl_paise":closed,
        "estimated_fees_paise":fees,
    }


def _ratio(numerator, denominator):
    if denominator == 0:
        return None
    with localcontext(Context(prec=40, rounding=ROUND_HALF_UP)):
        return format(Decimal(numerator) / denominator, ".4f")


def selected_case_statistics(cases):
    """Descriptive results of the processed cases, using reconciled replay amounts."""
    closed = [c["closed_trade_net_pnl_paise"] for c in cases if c["status"] == "POSITION_CLOSED"]
    gains = sum(value for value in closed if value > 0)
    losses = -sum(value for value in closed if value < 0)
    requested = sum(c["entry_requested_units"] for c in cases)
    filled = sum(c["entry_filled_units"] for c in cases)
    return {
        "cases": len(cases),
        "closed_cases": len(closed),
        "open_cases": sum(c["status"] == "OPEN_POSITION" for c in cases),
        "no_entry_fill_cases": sum(c["status"] == "NO_ENTRY_FILL" for c in cases),
        "positive_closed_cases": sum(value > 0 for value in closed),
        "negative_closed_cases": sum(value < 0 for value in closed),
        "breakeven_closed_cases": sum(value == 0 for value in closed),
        "winning_closed_net_pnl_paise": gains,
        "losing_closed_net_pnl_abs_paise": losses,
        "closed_case_net_pnl_sum_paise": sum(closed) if closed else None,
        "closed_case_profit_factor": _ratio(gains, losses),
        "mean_closed_case_net_pnl_paise": _ratio(sum(closed), len(closed)),
        "estimated_fees_all_processed_cases_paise": sum(c["estimated_fees_paise"] for c in cases),
        "entry_requested_units": requested,
        "entry_filled_units": filled,
        "entry_fill_pct": _ratio(filled * 100, requested),
    }


def _summary(cases):
    stats = selected_case_statistics(cases)
    return {
        **stats,
        "independent_closed_case_net_pnl_sum_paise": stats["closed_case_net_pnl_sum_paise"],
        "independent_case_estimated_fees_sum_paise": stats["estimated_fees_all_processed_cases_paise"],
        "combined_capital_or_equity_paise": None,
        "portfolio_return_pct": None,
        "portfolio_drawdown_pct": None,
    }


def verify_batch(root,*,expected_manifest_sha256):
    root=_checked_root(root)
    prepared,digest=_load_plan(root,expected_manifest_sha256)
    cases=[]
    for day,underlying,bundle,evidence_sha in prepared:
        result=run_prepared_replay(bundle,expected_evidence_sha256=evidence_sha)
        cases.append(_case_report(result,day,underlying,evidence_sha))
    if read_manifest(root/"batch.json")[1]!=digest:
        raise ValueError("Batch manifest changed during research")
    return {
        "schema":"titan.fo.independent-replay-batch-report.v1",
        "status":"INDEPENDENT_OFFLINE_CASES_ONLY",
        "batch_manifest_sha256":digest,"verified_cases":len(cases),"cases":cases,
        "by_underlying":{m:_summary([c for c in cases if c["underlying"]==m])
                         for m in ("NIFTY","BANKNIFTY")},
        "capital_carried_between_cases":False,
        "global_capital_authority_verified":False,"actual_market_data_verified":False,
        "strategy_performance_verified":False,"paper_order_authorized":False,
        "live_trading_authorized":False,"broker_orders_transmitted":0,
    }


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--manifest-sha256",required=True)
    a=p.parse_args(argv)
    try:
        result=verify_batch(a.root,expected_manifest_sha256=a.manifest_sha256)
    except (OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        print(json.dumps({"status":"BLOCKED","verified_cases":0,
                          "paper_order_authorized":False,"live_trading_authorized":False,
                          "broker_orders_transmitted":0}))
        return 2
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
