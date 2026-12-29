"""348–355: audited receive incident, costs and evidence; no worker control."""
from datetime import date
import fcntl
import json
import os
from pathlib import Path
import re
import sys

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import (dhan_evidence as e, dhan_monitor as m,
    dhan_session_quality as q, dhan_operator325 as operator, dhan_signal340 as signal,
    dhan_evidence347 as evidence)

SAFE_STAGES = frozenset(("CONSENT","INPUT","SESSION","PROFILE","CONTRACTS","REST",
    "CONNECT","SUBSCRIBE","RECEIVE","FRAME","REGRESSION","VALIDATION","STALE_GAP",
    "MONITOR","STRATEGY","REPLAY","RECONNECT","REAUTH","CLOSE","COVERAGE_SHORT",
    "CLOCK_INVALID","SESSION_EXPIRED","SESSION_END","LOSS_LIMIT","EMERGENCY","MANUAL","STARTUP"))
SAFE_REASONS = frozenset(("SOCKET_TIMEOUT","SOCKET_CLOSED","SOCKET_RESET","FRESHNESS_WINDOW",
    "REGRESSION_LIMIT","JOURNAL_WRITE","STALE_TRADE","PAIR_TIME_SKEW","FUTURE_TRADE","INSUFFICIENT_SIZE",
    "LENGTH_MISMATCH","UNEXPECTED_PACKET","CROSSED_BOOK","DISCONNECT","HANDSHAKE"))
PROFILE_REASON = re.compile(r"PROFILE_(?:HTTP_[1-5][0-9]{2}|HTTP_ERROR|TLS|TIMEOUT|DNS|TRANSPORT|VALIDATION)")
STREAM_REASON = re.compile(r"DISCONNECT_80[5-9]|HANDSHAKE_[1-5][0-9]{2}")
QUOTE_REASON = re.compile(r"HTTP_[1-5][0-9]{2}|HTTP_ERROR")


def safe_reason(stage, reason):
    if type(reason) is not str:
        return None
    if stage in ("PROFILE","REAUTH"):
        return reason if PROFILE_REASON.fullmatch(reason) else None
    if stage=="REST":
        return reason if reason in ("STALE_TRADE","PAIR_TIME_SKEW") or QUOTE_REASON.fullmatch(reason) else None
    if stage in SAFE_STAGES:
        return reason if reason in SAFE_REASONS or STREAM_REASON.fullmatch(reason) else None
    return None


def receive_audit(root, day=None):
    """Audit a completed or interrupted prefix; legacy reason null stays unknown."""
    with (root/"owner.lock").open("rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        check(not (root/"latest").is_symlink())
        folder=e.select_folder(root,day if day is not None else e.w.current(root).name)
        kind,tail=e.replay_kind(folder)
        row=q.quality(folder)
        raw_stage=tail.get("stage")
        stage=raw_stage if raw_stage in SAFE_STAGES else None
        reason=safe_reason(stage,tail.get("reason"))
        failure=("PROFILE" if stage in ("PROFILE","REAUTH","SESSION_EXPIRED","COVERAGE_SHORT")
                 else "STREAM" if stage in m.RETRY_STAGES or stage in ("FRAME","CLOSE") else
                 "REST" if stage=="REST" else "OTHER" if stage is not None else "INTERRUPTED")
        if stage=="SESSION_END" and tail["action"]=="STOPPED":
            failure=None
        recover=row["recovery"]
        feed=row["feed"]
        return dict(day=folder.name,replay=kind,terminal_action=tail["action"],stage=stage,
                    reason=reason,failure_domain=failure,underlying_root_cause_proven=False,
                    terminal_reason_available=reason is not None,
                    terminal_reason_legacy_unknown=stage=="RECEIVE" and reason is None,
                    samples=tail["samples"],last_sample_ist=tail["as_of"],closed=tail["closed"],
                    open_units=(tail["position"] or {}).get("units",0),
                    net_paise=row["net_paise"],retry_count=tail.get("retries"),
                    retry_limit=m.MAX_RECONNECTS,pauses=recover["causes"],
                    pause_groups=recover["pause_groups"],resumed_groups=recover["resumed_groups"],
                    unresumed_groups=recover["unresumed_groups"],
                    intervals_over_5s=feed["intervals_over_5s"],max_gap_ms=feed["interval_max_ms"],
                    normal_end=row["normal_end"],eligible_full_session=row["eligible_full_session"],
                    fresh_profile_check_separate=True,actual_feed_repaired=False,
                    broker_orders=0,paper_only=True,restart_allowed=False,promotion=False)


def burden(group):
    """Observed cost identities only, no counterfactual forecast."""
    movement,spread,slip,fees,gross,net=(group[k] for k in ("movement","spread","slip","fees","gross","net"))
    hurdle=spread+slip+fees
    check(movement-spread-slip==gross and gross-fees==net)
    n=group["closed"]
    check(n==group["wins"]+group["losses"]+group["breakeven_trades"])
    return dict(days=group["days"],closed=n,wins=group["wins"],losses=group["losses"],
                net_paise=net,fees_paise=fees,gross_paise=gross,movement_paise=movement,
                spread_paise=spread,slippage_paise=slip,cost_hurdle_paise=hurdle,
                realized_movement_shortfall_paise=max(0,hurdle-movement),
                mean_net_paise_ratio=[net,n] if n else None,
                mean_cost_paise_ratio=[hurdle,n] if n else None,
                profit_factor_ratio=group["profit_factor_ratio"],
                win_rate_ratio=[group["wins"],n] if n else None)


def cost_audit(root):
    r=operator.summary(root)
    return dict(eligible=burden(r["eligible"]),partial=burden(r["partial"]),
                unverified_days=r["unverified_days"],interrupted_days=r["interrupted_days"],
                required_days=r["required_days"],entry_quality_proven=False,
                predictive_edge_proven=False,weights_changed=False,
                descriptive_only=True,broker_orders=0,paper_only=True,promotion=False)


def validation_plan(root):
    r=signal.report(root)
    n=r["eligible"]["days"]
    return dict(eligible_days=n,partial_days=r["partial"]["days"],excluded_days=r["excluded_days"],
                minimum_full_days=r["required_days"],more_full_days=max(0,r["required_days"]-n),
                descriptive_split_available=r["descriptive_final_day"] is not None,
                fresh_independent_holdout_required=True,cost_adjusted_oos_required=True,
                partial_days_discovery_only=True,signal_labels_not_portfolio_pnl=True,
                predictive_edge_proven=False,independent_holdout_proven=False,weights_changed=False,
                policy_selected=False,broker_orders=0,paper_only=True,promotion=False)


def main():
    import resource
    os.umask(0o077);resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=Path.cwd()/"sessions"
    try:
        args=sys.argv[1:]
        if args==["--receive-audit"]:
            out=receive_audit(root)
        elif len(args)==2 and args[0]=="--receive-day":
            check(date.fromisoformat(args[1]).isoformat()==args[1])
            out=receive_audit(root,args[1])
        elif args==["--cost-audit"]:
            out=cost_audit(root)
        elif args==["--validation-plan"]:
            out=validation_plan(root)
        elif args==["--gate-audit"]:
            out=evidence.gate_audit(root)
        else:raise ValueError()
        print("PAPER RECEIVE 355",json.dumps(out,sort_keys=True,allow_nan=False));return 0
    except (Exception,KeyboardInterrupt):
        print("PAPER RECEIVE 355 UNVERIFIED | read-only | no restart or promotion")
        return 1
