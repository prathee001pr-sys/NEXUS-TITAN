"""334–340: independent, causal option-quote label research; no execution."""
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
import fcntl
import json
from pathlib import Path
import sqlite3
import sys

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_acceptance as a, dhan_evidence as e
from nexus_titan.operations import dhan_strategy as s, dhan_research333 as prior

ROLES=("baseline","premium","depth","candidate","cost_candidate","strict_candidate")
REGIMES=("RISING","FALLING","MIXED")
HOLD=4 # accepted observations after next-quote entry; not seconds
STRESS=5 # additional paise per unit per side
MAX_GAP=timedelta(seconds=5)


def mark(entry,exit,extra=0):
    """One hypothetical lot, independent capital, recorded quote sides and fees."""
    n=entry["lot"]
    buy=entry["ask"]+s.book.SLIP+extra
    sell=exit["bid"]-s.book.SLIP-extra
    if sell<=0:
        return None
    fees=s.book.fee("BUY",buy,n)+s.book.fee("SELL",sell,n)
    movement=(exit["bid"]-entry["bid"])*n
    spread=(entry["ask"]-entry["bid"])*n
    slip=2*(s.book.SLIP+extra)*n
    return dict(net=(sell-buy)*n-fees, fees=fees, movement=movement,spread=spread,slip=slip)


def regime(rows):
    bids=[q["bid"] for q in rows]
    return "RISING" if bids[0]<bids[1]<bids[2] else "FALLING" if bids[0]>bids[1]>bids[2] else "MIXED"


def calls(history,leg,vote):
    rows=[snap["rows"][leg] for snap in history]
    q=rows[-1]
    immediate=mark(q,q)
    check(immediate is not None)
    hurdle=-immediate["net"]
    # Only observed quotes through decision; not a forecast or fitted threshold.
    cost_ok=(q["bid"]-rows[0]["bid"])*q["lot"]>=hurdle
    robust_depth=min(q["buy_qty"],q["sell_qty"])>=2*q["lot"]
    candidate=vote["candidate"]
    return dict(baseline=True,premium=vote["premium"],depth=vote["depth"],candidate=candidate,
                cost_candidate=candidate and cost_ok,
                strict_candidate=candidate and cost_ok and robust_depth),regime(rows)


def outcome(segment,i,leg):
    """Common prospective label. Missing future is not a loss or a rejected entry."""
    if i+1>=len(segment):
        return "MISSING_ENTRY",None
    decision=segment[i][0]
    entry=segment[i+1][0]
    q=entry["rows"][leg]
    d=decision["rows"][leg]
    stamp=datetime.fromisoformat(entry["received"])
    if stamp.time()>=s.ENTRY_END:
        return "ENTRY_CUTOFF",None
    if not s.liquid(q) or q["traded"]<=decision["received"] or q["bid"]<d["bid"]:
        return "QUOTE_VETO",None
    n=q["lot"]
    buy=q["ask"]+s.book.SLIP
    debit=buy*n+s.book.fee("BUY",buy,n)
    immediate=mark(q,q)
    check(immediate is not None)
    if debit>min(s.INITIAL,s.MAX_DEBIT) or s.book.loss_stop(s.INITIAL+immediate["net"],s.INITIAL,s.LOSS_LIMIT):
        return "RISK_VETO",None
    if i+1+HOLD>=len(segment):
        return "MISSING_EXIT",None
    exit_snap=segment[i+1+HOLD][0]
    if datetime.fromisoformat(exit_snap["received"]).time()>=s.EXIT_AT:
        return "EXIT_CUTOFF",None
    end=exit_snap["rows"][leg]
    normal=mark(q,end)
    stress=mark(q,end,STRESS)
    if normal is None or stress is None:
        return "UNPRICEABLE_STRESS",None
    check(normal["net"]==normal["movement"]-normal["spread"]-normal["slip"]-normal["fees"])
    check(stress["net"]==stress["movement"]-stress["spread"]-stress["slip"]-stress["fees"])
    return "LABELLED",dict(**normal,stress_net=stress["net"])


def metric():
    return dict(opportunities=0,calls=0,labelled=0,wins=0,losses=0,flat=0,net_paise=0,
                fees_paise=0,stress_net_paise=0,unlabelled=Counter())


def score(row,call,status,label):
    row["opportunities"]+=1
    if not call:
        return
    row["calls"]+=1
    if status!="LABELLED":
        row["unlabelled"][status]+=1
        return
    row["labelled"]+=1
    net=label["net"]
    row["wins"]+=net>0
    row["losses"]+=net<0
    row["flat"]+=net==0
    row["net_paise"]+=net
    row["fees_paise"]+=label["fees"]
    row["stress_net_paise"]+=label["stress_net"]


def summarize(row):
    check(row["calls"]==row["labelled"]+sum(row["unlabelled"].values()))
    check(row["labelled"]==row["wins"]+row["losses"]+row["flat"])
    return dict(row,net_paise=row["net_paise"] if row["labelled"] else None,
                stress_net_paise=row["stress_net_paise"] if row["labelled"] else None,
                expectancy_paise_ratio=[row["net_paise"],row["labelled"]] if row["labelled"] else None)


def scan(segment,roles,regimes,legs):
    for i in range(2,len(segment)):
        snap,row=segment[i]
        if datetime.fromisoformat(snap["received"]).time()>=s.ENTRY_END:
            continue
        check(set(row["votes"])==set(s.book.LEGS))
        for leg in s.book.LEGS:
            selected,tag=calls([x[0] for x in segment[i-2:i+1]],leg,row["votes"][leg])
            status,label=outcome(segment,i,leg)
            for role,call in selected.items():
                score(roles[role],call,status,label)
                score(regimes[tag][role],call,status,label)
                score(legs[leg][role],call,status,label)


def read_day(folder):
    record=a.session_record(folder)
    roles={r:metric() for r in ROLES}
    regimes={k:{r:metric() for r in ROLES} for k in REGIMES}
    legs={k:{r:metric() for r in ROLES} for k in s.book.LEGS}
    segment=[]
    segments=0
    def flush():
        nonlocal segments
        if segment:
            scan(segment,roles,regimes,legs)
            segments+=1
            segment.clear()
    with closing(sqlite3.connect((folder/"events.sqlite").as_uri()+"?mode=ro",uri=True)) as db:
        for kind,raw,saved in db.execute("SELECT kind,snapshot,report FROM events ORDER BY seq"):
            if kind!="QUOTE":
                flush()
                continue
            snap,row=json.loads(raw),json.loads(saved)
            if segment:
                prev=segment[-1][0]
                if datetime.fromisoformat(snap["received"])-datetime.fromisoformat(prev["received"])>MAX_GAP:
                    flush()
            segment.append((snap,row))
    flush()
    return dict(day=record["day"],eligible=record["eligible_full_session"],
                digest=record["event_sha256"],samples=record["samples"],
                missing_minutes=record["missing_minutes"],
                intervals_over_5s=record["intervals_over_5s"],normal_end=record["normal_end"],
                segments=segments,roles=roles,regimes=regimes,legs=legs)


def merge(rows):
    total=metric()
    for row in rows:
        for key in total:
            if key=="unlabelled":
                total[key].update(row[key])
            else:
                total[key]+=row[key]
    return summarize(total)


def cohort(rows,detail=False):
    out=dict(days=len(rows),roles={r:merge([x["roles"][r] for x in rows]) for r in ROLES})
    if detail:
        for dim,keys in (("regimes",REGIMES),("legs",s.book.LEGS)):
            out[dim]={k:{r:merge([x[dim][k][r] for x in rows]) for r in ROLES} for k in keys}
    return out


def report(root,detail=False):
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
                rows.append(read_day(e.select_folder(root,item.name)))
            except Exception:
                excluded.append(item.name)
        full=[r for r in rows if r["eligible"]]
        partial=[r for r in rows if not r["eligible"]]
        # Fixed chronological comparison only; no threshold selection or proof.
        return dict(eligible=cohort(full,detail),partial=cohort(partial,detail),
                    days=[{k:x[k] for k in ("day","eligible","digest","samples","missing_minutes",
                                          "intervals_over_5s","normal_end","segments")} for x in rows],
                    excluded_days=excluded,required_days=3,
                    descriptive_final_day=cohort(full[-1:]) if len(full)>=3 else None,
                    descriptive_earlier_days=cohort(full[:-1]) if len(full)>=3 else None,
                    label_scope="overlapping independent quote probes, not portfolio P&L",
                    hold_observations=HOLD,extra_slippage_paise=STRESS,
                    option_bid_regime_only=True,market_regime_verified=False,
                    independent_risk_entry_veto_only=True,full_path_risk_replay=False,
                    independent_holdout_proven=False,predictive_edge_proven=False,
                    policy_selected=False,weights_changed=False,promotion=False,
                    paper_only=True,broker_orders=0)


def main():
    import os
    import resource
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=Path.cwd()/"sessions"
    try:
        args=sys.argv[1:]
        if args in (["--signals"],["--signals-detail"]):
            result=report(root,args==["--signals-detail"])
        elif args==["--session-check"]:
            result=prior.next_check(root)
            result.update(required_full_days=3,owner_calendar_check_required=True,
                          prior_session_review_required=True,monitor_comparison_required=True)
        else:
            raise ValueError()
        print("PAPER SIGNAL RESEARCH",json.dumps(result,sort_keys=True,allow_nan=False))
        return 0
    except (Exception,KeyboardInterrupt):
        print("PAPER SIGNAL LAB UNVERIFIED | read-only | no restart or promotion")
        return 1
