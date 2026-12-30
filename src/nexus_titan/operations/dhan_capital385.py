"""376–385: offline capital-protection experiments; never a worker or order path."""
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import (dhan_sensitivity375 as prior, dhan_candidate365 as baseline,
    dhan_strategy as s, dhan_portfolio as p, dhan_acceptance as a, dhan_evidence as e,
    dhan_session_watch as w)

# Frozen illustrative research limits (not production settings or loss guarantees).
DESIGN=dict(version=385,discovery_through="2026-12-31",max_debit_paise=500000,
            trade_mark_paise=25000,day_gross_loss_paise=50000,day_drawdown_paise=50000,
            consecutive_losses=2,shock_bps=500,prior_quotes=4,max_gap_ms=5000,
            max_trade_age_ms=3000,min_full_days=3,min_closed=10)
RULES={"risk_only385":(False,0),"capital385":(True,0),"capital_stress385":(True,5)}
NAMES=("reference","reference_stress","flat",*RULES)
FROZEN=sha256(w.encode(dict(design=DESIGN,rules=RULES)).encode()).hexdigest()


def entry_estimate(q,extra):
    """Observed entry and hypothetical shocked exit: not a worst-case bound."""
    n=q["lot"];buy=q["ask"]+s.book.SLIP+extra
    sell=q["bid"]*(10000-DESIGN["shock_bps"])//10000-s.book.SLIP-extra
    debit=n*buy+s.book.fee("BUY",buy,n)
    if sell<=0:return debit,None
    return debit,debit-n*sell+s.book.fee("SELL",sell,n)


def fresh(history,now,snap,leg):
    past=list(history)[-DESIGN["prior_quotes"]:]
    if len(past)<DESIGN["prior_quotes"]:return False
    times=[t for t,_ in past]+[now]
    if not all(timedelta(0)<b-a<=timedelta(milliseconds=DESIGN["max_gap_ms"])
               for a,b in zip(times,times[1:])):return False
    return all(timedelta(0)<=t-datetime.fromisoformat(v["rows"][leg]["traded"])<=
               timedelta(milliseconds=DESIGN["max_trade_age_ms"]) for t,v in past+[(now,snap)])


class Capital(p.Account):
    def __init__(self,name):
        self.cost,self.extra_cost=RULES[name]
        super().__init__("reference")
        self.extra=self.extra_cost
        self.reasons=Counter()
        self.gross_loss=self.streak=self.max_streak=self.max_debit=0
        self.max_loss=self.mark_triggers=self.overshoot=self.gap_exits=0
        self.lock_reason=None

    def lock(self):
        if self.gross_loss>=DESIGN["day_gross_loss_paise"]:return "GROSS_LOSS"
        if self.dd>=DESIGN["day_drawdown_paise"]:return "DRAWDOWN"
        if self.streak>=DESIGN["consecutive_losses"]:return "LOSS_STREAK"
        return None

    def reject(self,reason):
        self.reasons[reason]+=1
        self.rejected+=1
        self.pending=None

    def step(self,now,snap,votes,history,index):
        if self.position:
            count=len(self.trades)
            super().step(now,snap,votes,history,index)
            if len(self.trades)>count:
                loss=max(0,-self.trades[-1][3])
                self.gross_loss+=loss
                self.max_loss=max(self.max_loss,loss)
                self.streak=self.streak+1 if loss else 0
                self.max_streak=max(self.max_streak,self.streak)
                self.overshoot+=loss>DESIGN["trade_mark_paise"]
                self.gap_exits+=self.paths[-1]["reason"]=="GAP"
                self.lock_reason=self.lock_reason or self.lock()
            elif self.position and not self.invalid:
                marked_loss=self.position[3]-self.equity
                self.lock_reason=self.lock_reason or self.lock()
                if (marked_loss>=DESIGN["trade_mark_paise"] or self.lock_reason) and not self.path.trigger:
                    self.path.trigger="CAPITAL_MARK"
                    self.mark_triggers+=1
            return
        self.lock_reason=self.lock_reason or self.lock()
        if self.lock_reason:
            self.pending=None
            return
        if self.halted or self.invalid or now.time()>=s.ENTRY_END or len(self.trades)>=s.MAX_TRADES or (self.cooldown and now<self.cooldown):
            return super().step(now,snap,votes,history,index)
        if self.pending:
            leg=self.pending
            if not history:
                self.reject("HISTORY");return
            q=snap["rows"][leg];prev=history[-1][1]
            if not (votes.get(leg,{}).get("candidate",False) and s.liquid(q)
                    and q["traded"]>prev["received"] and q["bid"]>=prev["rows"][leg]["bid"]):
                return super().step(now,snap,votes,history,index)
        else:
            choices=[k for k,v in votes.items() if v["candidate"] and s.liquid(snap["rows"][k])]
            if len(choices)!=1:return super().step(now,snap,votes,history,index)
            leg=choices[0];q=snap["rows"][leg]
        if not fresh(history,now,snap,leg):
            self.reject("FRESH_HISTORY");return
        if self.cost:
            f=prior.features(history,now,snap,leg)
            why=prior.veto("rolling_cost",f)
            if why:
                self.reject("+".join(why));return
        debit,loss=entry_estimate(q,self.extra)
        if debit>min(DESIGN["max_debit_paise"],s.MAX_DEBIT,self.cash):
            self.reject("DEBIT");return
        remaining=min(DESIGN["trade_mark_paise"],DESIGN["day_gross_loss_paise"]-self.gross_loss,
                      DESIGN["day_drawdown_paise"]-(self.peak-self.cash))
        if loss is None or loss>remaining:
            self.reject("SHOCK_BUDGET");return
        super().step(now,snap,votes,history,index)
        if self.position:self.max_debit=max(self.max_debit,debit)


class Replay(baseline.Replay):
    def __init__(self):
        super().__init__()
        self.accounts={k:Capital(k) if k in RULES else p.Account(k) for k in NAMES}

    def finish(self,record):
        result=super().finish(record)
        for name in RULES:
            acc=self.accounts[name]
            result[name].update(gross_loss_paise=acc.gross_loss,max_loss_paise=acc.max_loss,
                max_debit_paise=acc.max_debit,max_loss_streak=acc.max_streak,
                lock_reason=acc.lock_reason,mark_triggers=acc.mark_triggers,
                gap_exits=acc.gap_exits,trade_loss_overshoots=acc.overshoot,
                gross_budget_breached=acc.gross_loss>DESIGN["day_gross_loss_paise"],
                drawdown_budget_breached=acc.dd>DESIGN["day_drawdown_paise"])
        return result


def read_day(folder):
    record=a.session_record(folder)
    r=Replay();digest=sha256()
    with closing(sqlite3.connect((folder/"events.sqlite").as_uri()+"?mode=ro",uri=True)) as db:
        for seq,kind,raw,saved in db.execute("SELECT seq,kind,snapshot,report FROM events ORDER BY seq"):
            digest.update((w.encode([seq,kind,raw,saved])+"\n").encode())
            r.event(json.loads(raw),json.loads(saved))
    check(digest.hexdigest()==record["event_sha256"])
    return dict(day=record["day"],eligible=record["eligible_full_session"],digest=record["event_sha256"],
                gaps=record["intervals_over_5s"],max_gap_ms=record["max_gap_ms"],
                pauses=record["pause_events"],missing_minutes=record["missing_minutes"],
                normal_end=record["normal_end"],samples=record["samples"],accounts=r.finish(record))


def summary(rows,name,ref):
    r=prior.pair_summary(rows,name,ref)
    selected=[q["accounts"][name] for q in rows if q["day"] in r["dates"]]
    r.update(days_with_trades=sum(z["closed"]>0 for z in selected),
             losing_days=sum(z["net_paise"]<0 for z in selected),
             zero_trade_days=sum(z["closed"]==0 for z in selected))
    if name in RULES:
        r.update(trade_loss_overshoots=sum(z["trade_loss_overshoots"] for z in selected),
                 gross_budget_breach_days=sum(z["gross_budget_breached"] for z in selected),
                 drawdown_budget_breach_days=sum(z["drawdown_budget_breached"] for z in selected),
                 locked_days=sum(z["lock_reason"] is not None for z in selected),
                 max_loss_paise=max((z["max_loss_paise"] for z in selected),default=None),
                 max_debit_paise=max((z["max_debit_paise"] for z in selected),default=None),
                 mark_triggers=sum(z["mark_triggers"] for z in selected),
                 gap_exits=sum(z["gap_exits"] for z in selected))
    return r


def cohort(rows):
    return dict(days=len(rows),feed=dict(samples=sum(r["samples"] for r in rows),
                gaps=sum(r["gaps"] for r in rows),max_gap_ms=max((r["max_gap_ms"] for r in rows),default=None),
                pauses=sum(r["pauses"] for r in rows),missing_minutes=sum(r["missing_minutes"] for r in rows),
                normal_ends=sum(r["normal_end"] for r in rows)),
                pairs={k:summary(rows,k,"reference_stress" if k=="capital_stress385" else "reference")
                       for k in ("flat",*RULES)})


def gate(rows):
    keys=("capital385","capital_stress385","reference","reference_stress")
    common=[r for r in rows if all(r["accounts"][k]["valid"] for k in keys)]
    reasons=[]
    if len(common)<DESIGN["min_full_days"]:reasons.append("MIN_COMMON_FULL_DAYS")
    for k,ref in ((keys[0],keys[2]),(keys[1],keys[3])):
        z=summary(common,k,ref)
        if z["closed"]<DESIGN["min_closed"]:reasons.append(k+":MIN_TRADES")
        if z["net_paise"] is None or z["net_paise"]<=0:reasons.append(k+":NET_NOT_POSITIVE")
        if z["delta_paise"] is None or z["delta_paise"]<=0:reasons.append(k+":REFERENCE_NOT_BEATEN")
        if z["trade_loss_overshoots"] or z["gross_budget_breach_days"] or z["drawdown_budget_breach_days"] or z["halted_days"]:
            reasons.append(k+":RISK_BREACH")
    return dict(common_days=len(common),reasons=reasons,numeric_conditions_met=not reasons,
                independent_holdout_proven=False,promotion=False,owner_review_required=True)


def report(root,detail=False):
    with (root/"owner.lock").open("rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        rows=[];excluded=[]
        for folder in sorted(root.iterdir()):
            try:
                if date.fromisoformat(folder.name).isoformat()!=folder.name:continue
            except ValueError:continue
            try:rows.append(read_day(e.select_folder(root,folder.name)))
            except Exception:excluded.append(folder.name)
        prospective=[r for r in rows if r["eligible"] and r["day"]>DESIGN["discovery_through"]]
        return dict(design_sha256=FROZEN,partial=cohort([r for r in rows if not r["eligible"]]),
                    historical=cohort([r for r in rows if r["eligible"] and r not in prospective]),
                    prospective=cohort(prospective),prospective_gate=gate(prospective),
                    excluded_days=excluded,days=rows if detail else len(rows),
                    loss_free_guaranteed=False,actual_feed_repaired=False,policy_selected=False,
                    predictive_edge_proven=False,weights_changed=False,broker_orders=0,paper_only=True,promotion=False)


def main():
    import resource
    os.umask(0o077);resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    try:
        args=sys.argv[1:]
        if args==["--capital-design"]:out=dict(design=DESIGN,rules=RULES,design_sha256=FROZEN,loss_free_guaranteed=False,broker_orders=0,promotion=False)
        elif args in (["--capital-study"],["--capital-detail"]):out=report(Path.cwd()/"sessions",args==["--capital-detail"])
        else:raise ValueError()
        print("PAPER CAPITAL 385",json.dumps(out,sort_keys=True,allow_nan=False));return 0
    except (Exception,KeyboardInterrupt):
        print("PAPER CAPITAL 385 UNVERIFIED | no restart or promotion");return 1
