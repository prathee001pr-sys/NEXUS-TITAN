"""326–333: audited, read-only research and operator evidence. No promotion."""
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
import fcntl
import json
from pathlib import Path
import sys
import sqlite3

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_acceptance as a, dhan_evidence as e
from nexus_titan.operations import dhan_review as review, dhan_runtime319 as runtime
from nexus_titan.operations.dhan_attribution import Attribution
from nexus_titan.operations import dhan_operator325 as op, dhan_session_watch as w

# Fixed before looking at any new journals. No winner selection or tuning.
POLICIES = ("reference", "early", "cost", "combined", "joint", "protect",
            "reference_stress", "joint_stress", "protect_stress", "flat")


def costs(trades):
    """Realized costs and loss decomposition; no hypothetical fill repricing."""
    totals = {k: sum(t[k] for t in trades)
              for k in ("movement", "spread", "slip", "gross", "fees", "net")}
    check(totals["movement"]-totals["spread"]-totals["slip"]==totals["gross"])
    check(totals["gross"]-totals["fees"]==totals["net"])
    classes=Counter()
    for t in trades:
        check(all(type(t[k]) is int for k in totals))
        check(all(t[k]>=0 for k in ("spread","slip","fees")))
        check(t["movement"]-t["spread"]-t["slip"]==t["gross"] and t["gross"]-t["fees"]==t["net"])
        classes["NET_WIN" if t["net"]>0 else "NET_FLAT" if t["net"]==0 else
                "FEES_ERASED_GROSS_PROFIT" if t["gross"]>0 else
                "EXECUTION_COST_ERASED_MOVEMENT" if t["movement"]>0 else
                "NONPOSITIVE_MOVEMENT"]+=1
    hurdle=totals["spread"]+totals["slip"]+totals["fees"]
    return dict(**totals, closed=len(trades), classes=dict(classes),
                cost_hurdle_paise=hurdle,
                movement_to_cost_ratio=[totals["movement"],hurdle] if hurdle else None)


def read_day(folder):
    record=a.session_record(folder)
    audit=Attribution()
    vetoes=0
    with closing(sqlite3.connect((folder/"events.sqlite").as_uri()+"?mode=ro",uri=True)) as db:
        for raw,saved in db.execute("SELECT snapshot,report FROM events ORDER BY seq"):
            row=json.loads(saved)
            audit.event(json.loads(raw),row)
            vetoes+=row["action"] in ("VETO_QUOTE","VETO_RISK")
    trades=audit.finish(dict(closed=record["closed"],fees=record["fees_paise"],
                             net=record["net_paise"]),vetoes)["trades"]
    result=costs(trades)
    check(result["net"]==record["net_paise"] and result["closed"]==record["closed"])
    base=dict(day=folder.name, eligible=record["eligible_full_session"],
              event_sha256=record["event_sha256"],samples=record["samples"],
              economics=result,trades=[{k:t[k] for k in ("leg","reason","net","fees","gross","movement","spread","slip")} for t in trades])
    try:
        row=review.evaluate(folder)
        check(row["net"]==record["net_paise"] and row["closed"]==record["closed"])
        check(row["fees"]==record["fees_paise"] and row["samples"]==record["samples"])
        check(row["attribution"]["trades"]==trades)
        policies={k:{f:row["portfolios"][k][f] for f in
                         ("valid","closed","wins","net","fees","drawdown","halted","missing","rejected")}
                  for k in POLICIES}
    except Exception:
        return dict(base,research_status="COMPARISON_UNVERIFIED",scores=None,paired=None,policies=None)
    return dict(base,research_status="REPLAY_VERIFIED",scores=row["scores"],
                paired=row["study"]["paired"],policies=policies)


def policy_totals(rows):
    # Common valid dates, same capital resets. Invalid candidates never count as zero.
    common=[r for r in rows if r["policies"] is not None and all(r["policies"][k]["valid"] for k in POLICIES)]
    totals={}
    for key in POLICIES:
        items=[r["policies"][key] for r in common]
        net=sum(x["net"] for x in items)
        totals[key]=dict(net_paise=net if common else None,closed=sum(x["closed"] for x in items),
                         wins=sum(x["wins"] for x in items),fees_paise=sum(x["fees"] for x in items),
                         worst_day_drawdown_paise=max((x["drawdown"] for x in items),default=None),
                         days_with_trades=sum(x["closed"]>0 for x in items),
                         halted_days=sum(x["halted"] for x in items),
                         delta_paise=net-sum(r["policies"]["reference"]["net"] for r in common) if common else None)
    return dict(common_days=len(common), excluded_days=len(rows)-len(common),
                dates=[r["day"] for r in common], policies=totals)


def cohorts(rows):
    eligible=[r for r in rows if r["eligible"]]
    partial=[r for r in rows if not r["eligible"]]
    # Chronological final-date comparison, only if >=3 *eligible* days.
    # This is descriptive, not independent out-of-sample validation.
    split=len(eligible)>=3
    return dict(eligible=policy_totals(eligible),partial=policy_totals(partial),
                earlier_eligible=policy_totals(eligible[:-1]) if split else None,
                final_eligible=policy_totals(eligible[-1:]) if split else None,
                chronological_split_available=split, independent_holdout_proven=False,
                policy_selected=False, weights_changed=False, promotion=False)


def report(root):
    with (root/"owner.lock").open("rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        rows=[]; excluded=[]
        for item in sorted(root.iterdir()):
            try:
                if date.fromisoformat(item.name).isoformat()!=item.name:
                    continue
            except ValueError:
                continue
            try:
                folder=e.select_folder(root,item.name)
                row=read_day(folder)
            except Exception:
                excluded.append(item.name)
            else:
                rows.append(row)
        eligible=[r for r in rows if r["eligible"]]
        partial=[r for r in rows if not r["eligible"]]
        def combine(group):
            data=[t for r in group for t in r["trades"]]
            return dict(days=len(group), economics=costs(data),
                        by_leg={leg:costs([t for t in data if t["leg"]==leg]) for leg in
                                ("NIFTY_CE","NIFTY_PE","BANKNIFTY_CE","BANKNIFTY_PE")})
        # No inference about returns from the next-bid directional counts.
        signal_counts={role:{k:sum(r["scores"][role][k] for r in eligible if r["scores"] is not None) for k in
                            ("calls","higher","missed")}
                       for role in ("baseline","premium","depth","candidate")}
        return dict(sessions=rows, excluded_days=excluded, eligible=combine(eligible), partial=combine(partial),
                    comparisons=cohorts(rows), eligible_signal_counts=signal_counts,
                    eligible_signal_days=sum(r["scores"] is not None for r in eligible),
                    comparison_unverified_days=[r["day"] for r in rows if r["policies"] is None],
                    required_days=3, predictive_edge_proven=False, paper_only=True,
                    broker_orders=0, promotion=False)


def next_check(root, clock=w.now):
    """Local planning only -- next weekday is not a verified exchange session."""
    with (root/"owner.lock").open("rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        today=runtime.auth.feed._aware(clock()).date()
        day=today+timedelta(days=1)
        while day.weekday()>=5:
            day+=timedelta(days=1)
        try:
            prior=runtime.prior(root,day,False)
        except Exception:
            prior="PRIOR_UNVERIFIED"
        try:
            version=runtime.dependency()
        except Exception:
            version=None
        return dict(candidate_day=day.isoformat(),exchange_calendar_verified=False,
                    prior=prior,websocket_version=version,local_dependencies_ok=version is not None,
                    owner_window_ist="09:00:00–09:14:59",requires_fresh_profile=True,
                    profile_verified=False,starts_worker=False,launch_permit=False,
                    restart_allowed=False,paper_only=True,broker_orders=0)


def monitor_check(root):
    """Read-only Android comparison fields; not a phone delivery assertion."""
    r=op.receipt(root)
    check(r["paper_only"] is True and r["broker_orders"]==0)
    state=r["state"]
    return dict(receipt=r, attention_required=state!="FRESH",
                compare_fields=["sample_ist","samples","state","cause","leg","units","pending",
                                "cash_paise","net_paise","fees_paise","closed","broker_orders"],
                match_same_sample_required=True,android_delivery_verified=False,
                starts_worker=False,restart_allowed=False,paper_only=True,broker_orders=0)


def main():
    import os
    import resource
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=Path.cwd()/"sessions"
    try:
        args=sys.argv[1:]
        if args in (["--research"],["--research-detail"]):
            result=report(root)
            if args==["--research"]:
                result={k:v for k,v in result.items() if k!="sessions"}
                for group in ("eligible","partial"):
                    result[group].pop("by_leg")
                for group in ("eligible","partial","earlier_eligible","final_eligible"):
                    block=result["comparisons"][group]
                    if block:
                        block["policies"]={k:{f:v[f] for f in ("net_paise","closed","delta_paise")}
                                           for k,v in block["policies"].items()}
        elif args==["--next-check"]:
            result=next_check(root)
        elif args==["--monitor-check"]:
            result=monitor_check(root)
        else:
            raise ValueError()
        print("PAPER RESEARCH",json.dumps(result,sort_keys=True,allow_nan=False))
        return 0
    except (Exception,KeyboardInterrupt):
        print("PAPER RESEARCH UNVERIFIED | read-only | no restart or promotion")
        return 1
