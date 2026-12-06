"""Serial, flat-only research cash projection across selected F&O cases.

Uses existing pinned replay; never mutates a trading ledger or creates orders.
Only one predeclared case per distinct date. No overnight inventory valuation.
"""
from __future__ import annotations

import argparse
import hmac
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"src"))

from nexus_titan.data.fo_manifest import read_manifest,require_fields
from scripts.verify_fo_replay_batch import (
    _checked_root, _digest, _load_plan, _case_report, _int, selected_case_statistics,
)
from scripts.verify_prepared_fo_replay import run_prepared_replay


def _policy(root,expected):
    if not _digest(expected):
        raise ValueError("Explicit sequence policy digest required")
    path=root/"sequence.json"
    if path.is_symlink():
        raise ValueError("Linked sequence policy blocked")
    raw,digest=read_manifest(path)
    if not hmac.compare_digest(expected,digest):
        raise ValueError("Sequence policy digest mismatch")
    require_fields(raw,("schema","batch_manifest_sha256","initial_cash_paise",
                        "max_filled_entry_debit_bps","closed_drawdown_stop_bps",
                        "consecutive_loss_stop"))
    if (raw["schema"]!="titan.fo.flat-cash-sequence.v1"
            or not _digest(raw["batch_manifest_sha256"])):
        raise ValueError("Invalid cash sequence policy")
    for k,high in (("initial_cash_paise",10**15),("max_filled_entry_debit_bps",10000),
                   ("closed_drawdown_stop_bps",10000),("consecutive_loss_stop",12)):
        if type(raw[k]) is not int or not 1<=raw[k]<=high:
            raise ValueError("Explicit bounded research limits required")
    return raw,digest


def verify_sequence(root,*,expected_policy_sha256):
    root=_checked_root(root)
    policy,digest=_policy(root,expected_policy_sha256)
    prepared,batch_digest=_load_plan(root,policy["batch_manifest_sha256"], include_source_classes=True)
    if len({day for day, _, _, _, _ in prepared}) != len(prepared):
        raise ValueError("Only one case per distinct session date supported")
    classes = {source_class for _, _, _, _, source_class in prepared}
    if len(classes) != 1:
        raise ValueError("Mixed replay source classes require separate cash sequences")
    source_class = next(iter(classes))
    if source_class == "OPERATOR_DECLARED_PAPER" and len({market for _, market, _, _, _ in prepared}) != 1:
        raise ValueError("Operator-declared cash requires one market per sequence")
    initial=policy["initial_cash_paise"]
    cash=peak=initial
    losses=0
    max_dd=0
    cases=[]
    stop=None
    for day, market, bundle, ev, _ in prepared:
        result=run_prepared_replay(bundle,expected_evidence_sha256=ev,
                                   research_cash_paise=cash)
        c=_case_report(result,day,market,ev)
        if result.get("source_class") != source_class or result.get("source_class_authenticated") is not False:
            raise ValueError("Replayed preparation source class mismatch")
        q=result["quote_replay"]
        derivation=result.get("derived_research_cash")
        if (type(derivation) is not dict or derivation.get("derived_starting_cash_paise")!=cash
                or not _digest(derivation.get("original_plan_sha256"))
                or not _digest(derivation.get("derived_plan_sha256"))
                or q.get("plan_sha256")!=derivation["derived_plan_sha256"]
                or c["starting_cash_paise"]!=cash):
            raise ValueError("Sequence cash derivation mismatch")
        if c["status"]=="OPEN_POSITION":
            raise ValueError("Unresolved inventory blocks flat cash sequence")
        debit=_int(q["entry"]["notional_paise"],nonnegative=True)+_int(q["entry"]["fees_paise"],nonnegative=True)
        if debit*10000>cash*policy["max_filled_entry_debit_bps"]:
            # No real order or ledger write occurred. Reject the projection;
            # this cap is on modeled filled entry debit, not submitted notional.
            raise ValueError("Projected filled entry debit exceeds research limit")
        if _int(q["entry"]["cash_after_paise"],nonnegative=True)!=cash-debit:
            raise ValueError("Entry cash conservation mismatch")
        pnl=c["closed_trade_net_pnl_paise"]
        end=c["ending_cash_paise"]
        if end!=cash+(pnl or 0):
            raise ValueError("Sequence cash conservation mismatch")
        if c["status"]=="NO_ENTRY_FILL" and (debit or end!=cash or c["estimated_fees_paise"]):
            raise ValueError("Unfilled case changed cash")
        cash=end
        peak=max(peak,cash)
        # Round drawdown upward to an integer basis point for a conservative display.
        dd=((peak-cash)*10000+peak-1)//peak
        max_dd=max(max_dd,dd)
        if pnl is not None:
            losses=losses+1 if pnl<0 else 0
        cases.append(dict(c,filled_entry_debit_paise=debit,
                          closed_cash_drawdown_bps=dd,consecutive_losses=losses,
                          derived_research_cash=derivation))
        if cash==0:
            stop="CASH_EXHAUSTED"
        elif (peak-cash)*10000>=peak*policy["closed_drawdown_stop_bps"]:
            stop="CLOSED_CASH_DRAWDOWN_LIMIT"
        elif losses>=policy["consecutive_loss_stop"]:
            stop="CONSECUTIVE_CLOSED_LOSS_LIMIT"
        if stop:
            break
    if (read_manifest(root/"batch.json")[1]!=batch_digest
            or read_manifest(root/"sequence.json")[1]!=digest):
        raise ValueError("Sequence manifest changed during research")
    closed=[c["closed_trade_net_pnl_paise"] for c in cases if c["status"]=="POSITION_CLOSED"]
    if cash!=initial+sum(closed):
        raise ValueError("Final sequence conservation mismatch")
    return {
        "schema":"titan.fo.flat-cash-sequence-report.v1",
        "status":"STOPPED_RESEARCH_LIMIT" if stop else "FLAT_RESEARCH_SEQUENCE_COMPLETE",
        "stop_reason":stop,"policy_sha256":digest,"batch_manifest_sha256":batch_digest,
        "source_class": source_class, "source_class_authenticated": False,
        "planned_cases":len(prepared),"completed_cases":len(cases),
        "unprocessed_cases":len(prepared)-len(cases),"cases":cases,
        "initial_cash_paise":initial,"ending_cash_paise":cash,
        "net_closed_pnl_paise":sum(closed),"estimated_fees_paise":sum(c["estimated_fees_paise"] for c in cases),
        "maximum_closed_cash_drawdown_bps":max_dd,
        "selected_case_statistics": selected_case_statistics(cases),
        "by_underlying": {
            market: selected_case_statistics([case for case in cases if case["underlying"] == market])
            for market in ("NIFTY", "BANKNIFTY")
        },
        "intratrade_drawdown_pct":None,"profit_factor":None,
        "capital_carried_between_flat_cases":True,
        "inventory_carried_between_cases":False,
        "global_risk_veto_verified":False,"global_capital_authority_verified":False,
        "actual_market_data_verified":False,"strategy_performance_verified":False,
        "paper_order_authorized":False,"live_trading_authorized":False,"broker_orders_transmitted":0,
    }


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--policy-sha256",required=True)
    a=p.parse_args(argv)
    try:
        result=verify_sequence(a.root,expected_policy_sha256=a.policy_sha256)
    except (OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        print(json.dumps({"status":"BLOCKED","paper_order_authorized":False,
                          "live_trading_authorized":False,"broker_orders_transmitted":0}))
        return 2
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
    return 0 if result["status"]=="FLAT_RESEARCH_SEQUENCE_COMPLETE" else 3


if __name__=="__main__":
    raise SystemExit(main())
