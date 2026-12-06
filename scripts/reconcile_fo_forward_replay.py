"""Reconcile a pinned forward progress inventory with fresh flat replay.

Only one selected closed option case per traded day. No-trade claims are
unverified declarations, not proof of absent signals or orders. No orders,
strategy authentication, actual market performance or release authority.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.inspect_fo_forward_progress import inspect_progress, _load_plan
from scripts.verify_fo_cash_sequence import verify_sequence
from scripts.verify_fo_replay_batch import _checked_root
from scripts.verify_prepared_fo_replay import UNCLASSIFIED
from nexus_titan.research.fo_regime_review import _digest

SCHEMA = "titan.fo.forward-replay-reconciliation.v1"


def reconcile(progress, sequence, starting):
    if (progress["status"] not in ("IN_PROGRESS_UNVERIFIED", "ALL_DECLARED_SESSIONS_RECORDED_UNVERIFIED")
            or progress["recorded_sessions"] != progress["due_sessions"]
            or progress["contiguous_flat_clean_sessions"] != progress["recorded_sessions"]
            or progress["missing_due_dates"] or progress["review_required_sessions"]
            or sequence["status"] != "FLAT_RESEARCH_SEQUENCE_COMPLETE"
            or sequence["unprocessed_cases"] != 0
            or sequence["initial_cash_paise"] != starting):
        raise ValueError("Incomplete, unsafe or stopped evidence")
    for report in (progress, sequence):
        if (report["paper_order_authorized"] is not False
                or report["live_trading_authorized"] is not False
                or type(report["broker_orders_transmitted"]) is not int
                or report["broker_orders_transmitted"] != 0):
            raise ValueError("Unexpected execution authority")
    claimed = [r for r in progress["sessions"] if r["status"] == "RECORDED_UNVERIFIED"]
    source_class = progress["source_class"]
    if (source_class not in ("FABRICATED_QA", "OPERATOR_DECLARED_PAPER")
            or progress["source_class_authenticated"] is not False
            or any(row["source_class"] != source_class for row in claimed)):
        raise ValueError("Single unauthenticated forward source class required")
    replay_class = sequence["source_class"]
    expected_classes = ("FABRICATED_QA", UNCLASSIFIED) if source_class == "FABRICATED_QA" else (source_class,)
    if replay_class not in expected_classes or sequence["source_class_authenticated"] is not False:
        raise ValueError("Forward claim and replay source classes disagree")
    traded = [r for r in claimed if r["outcome"] == "TRADED"]
    cases = sequence["cases"]
    if (not traded or len(cases) != len(traded)
            or sequence["completed_cases"] != len(cases)
            or sequence["planned_cases"] != len(cases)):
        raise ValueError("Exact traded-day replay coverage required")
    matches = []
    for day, case in zip(traded, cases, strict=True):
        if (case["session_date"] != day["session_date"]
                or case["underlying"] != progress["underlying"]
                or case["status"] != "POSITION_CLOSED" or day["closed_trades"] != 1
                or case["remaining_units"] != 0 or case["remaining_cost_basis_paise"] != 0):
            raise ValueError("Closed case identity or trade count mismatch")
        requires_pin = source_class == "OPERATOR_DECLARED_PAPER" or "replay_evidence_sha256" in day
        if requires_pin and day.get("replay_evidence_sha256") != case["evidence_sha256"]:
            raise ValueError("Forward day must pin the matching replay preparation")
        for a, b in (("starting_cash_paise", "opening_cash_paise"),
                     ("ending_cash_paise", "closing_cash_paise"),
                     ("closed_trade_net_pnl_paise", "claimed_net_pnl_paise"),
                     ("estimated_fees_paise", "fees_paise")):
            if type(case[a]) is not int or case[a] != day[b]:
                raise ValueError("Session replay cash, fees or P&L mismatch")
        matches.append({"session_date": day["session_date"],
                        "record_sha256": day["record_sha256"],
                        "preparation_evidence_sha256": case["evidence_sha256"],
                        "net_pnl_paise": case["closed_trade_net_pnl_paise"],
                        "fees_paise": case["estimated_fees_paise"]})
    if (sequence["ending_cash_paise"] != progress["contiguous_claimed_ending_cash_paise"]
            or sequence["net_closed_pnl_paise"] != progress["contiguous_claimed_net_pnl_paise"]
            or sequence["estimated_fees_paise"] != sum(r["fees_paise"] for r in claimed)
            or sequence["maximum_closed_cash_drawdown_bps"] !=
                progress["contiguous_claimed_max_day_close_drawdown_bps"]):
        raise ValueError("Aggregate replay reconciliation mismatch")
    return {"schema": SCHEMA, "status": "SELECTED_REPLAY_ARITHMETIC_MATCH_ONLY",
            "underlying": progress["underlying"], "plan_sha256": progress["plan_sha256"],
            "source_class": source_class, "source_class_authenticated": False,
            "replay_source_class": replay_class,
            "index_sha256": progress["index_sha256"], "policy_sha256": sequence["policy_sha256"],
            "progress_receipt_sha256": _digest(progress), "sequence_receipt_sha256": _digest(sequence),
            "matched_traded_sessions": len(matches), "matches": matches,
            "unverified_no_trade_dates": [r["session_date"] for r in claimed if r["outcome"] == "NO_TRADE"],
            "not_due_dates": progress["not_due_dates"],
            "selected_replay_statistics": sequence["selected_case_statistics"],
            "ending_cash_paise": sequence["ending_cash_paise"],
            "net_closed_pnl_paise": sequence["net_closed_pnl_paise"],
            "maximum_day_close_drawdown_bps": sequence["maximum_closed_cash_drawdown_bps"],
            "no_trade_decisions_verified": False, "strategy_identity_authenticated": False,
            "market_data_authenticated": False, "broker_costs_reconciled": False,
            "global_risk_veto_verified": False, "global_capital_authority_verified": False,
            "forward_paper_performance_verified": False, "production_ready": False,
            "strategy_promotion_authorized": False, "paper_order_authorized": False,
            "live_trading_authorized": False, "broker_orders_transmitted": 0}


def run(root, replay_root, *, plan_sha256, index_sha256, policy_sha256, as_of):
    root, replay_root = _checked_root(root), _checked_root(replay_root)
    if root == replay_root:
        raise ValueError("Distinct private evidence directories required")
    args = dict(plan_sha256=plan_sha256, index_sha256=index_sha256, as_of=as_of)
    progress = inspect_progress(root, **args)
    _, _, starting = _load_plan(root, plan_sha256)
    sequence = verify_sequence(replay_root, expected_policy_sha256=policy_sha256)
    result = reconcile(progress, sequence, starting)
    if (inspect_progress(root, **args) != progress
            or verify_sequence(replay_root, expected_policy_sha256=policy_sha256) != sequence):
        raise ValueError("Source evidence changed during reconciliation")
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True, type=Path)
    p.add_argument("--replay-root", required=True, type=Path)
    for name in ("plan-sha256", "index-sha256", "policy-sha256", "as-of"):
        p.add_argument("--"+name, required=True)
    args = vars(p.parse_args(argv))
    try:
        result = run(**args)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError, RuntimeError):
        print(json.dumps({"schema": SCHEMA, "status": "BLOCKED", "paper_order_authorized": False,
                          "live_trading_authorized": False, "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
