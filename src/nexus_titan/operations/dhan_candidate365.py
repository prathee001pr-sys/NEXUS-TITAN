"""356–365: offline independent-account policy comparison, never a worker."""
from collections import Counter, deque
from contextlib import closing
from datetime import date, datetime, timedelta
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import (dhan_acceptance as acceptance, dhan_evidence as evidence,
    dhan_portfolio as p, dhan_signal340 as labels, dhan_strategy as s, dhan_session_watch as w)

# Frozen research design, not optimized on historical journals. Date partition
# alone cannot prove that a sample was unseen or independently held out.
DESIGN = dict(version=365, discovery_through="2026-12-29", history_quotes=4,
              max_history_seconds=15, spread_bps_max=20, depth_lots=2,
              stress_extra_paise_per_unit=5, momentum_to_stressed_cost_min=1,
              research_min_full_days=3, research_min_closed=10)
RULES = {
    "cost365": ("cost",False,0),
    "liquidity365": ("liquidity",False,0),
    "regime365": ("regime",False,0),
    "joint365": ("joint",False,0),
    "joint_adaptive365": ("joint",True,0),
    "joint_adaptive_stress365": ("joint",True,5),
}
NAMES = ("reference","reference_stress","flat",*RULES)
PAIRS = (("joint_adaptive365","joint_adaptive_stress365"),)
DESIGN_SHA256 = sha256(w.encode(dict(design=DESIGN,rules=RULES)).encode()).hexdigest()


def entry_features(history, now, snap, leg):
    """Only accepted quotes at/before the decision; never extrapolate future prices."""
    check(leg in s.book.LEGS)
    prior=list(history)[-(DESIGN["history_quotes"]-1):]
    if len(prior)<DESIGN["history_quotes"]-1:
        return None
    if now-prior[0][0]>timedelta(seconds=DESIGN["max_history_seconds"]):
        return None
    check(all(t<now for t,_ in prior))
    quotes=[old for _,old in prior]+[snap]
    opposite=leg[:-2]+("PE" if leg.endswith("CE") else "CE")
    rows=[v["rows"][leg] for v in quotes]
    other=[v["rows"][opposite]["bid"] for v in quotes]
    q=rows[-1]
    stressed=labels.mark(q,q,DESIGN["stress_extra_paise_per_unit"])
    if stressed is None:
        return dict(unpriceable=True)
    hurdle=-stressed["net"]
    check(hurdle>0)
    movement=(q["bid"]-rows[0]["bid"])*q["lot"]
    rising=all(a["bid"]<b["bid"] for a,b in zip(rows,rows[1:]))
    # Option-pair relative quote regime only; not an underlying-index signal.
    depth=all(min(r["buy_qty"],r["sell_qty"])>=DESIGN["depth_lots"]*r["lot"] for r in rows[-2:])
    tight=all((r["ask"]-r["bid"])*10000<=r["bid"]*DESIGN["spread_bps_max"] for r in rows[-2:])
    regime=rising and other[-1]<=other[0]
    return dict(cost=movement>=hurdle*DESIGN["momentum_to_stressed_cost_min"],
                liquidity=depth and tight,regime=regime,depth=depth,tight=tight,
                movement_paise=movement,stressed_hurdle_paise=hurdle)


def rejected(mode, info):
    if info is None:return ("HISTORY",)
    if info.get("unpriceable"):return ("UNPRICEABLE",)
    keys=("cost","liquidity","regime") if mode=="joint" else (mode,)
    return tuple(k.upper() for k in keys if not info[k])


class Candidate(p.Account):
    """Reuse independent capital/risk/cooldown/next-quote engine; only restrict entries."""
    def __init__(self, name):
        mode,adaptive,extra=RULES[name]
        # The existing protect path uses causal observations; triggers execute
        # on the next accepted quote. Its fixed limit is 8 observations.
        super().__init__("protect" if adaptive else "reference")
        self.mode=mode
        self.adaptive=adaptive
        self.extra=extra
        self.filter=None
        self.reasons=Counter()
        self.decisions=0
        self.confirmations=0

    def step(self, now, snap, votes, history, index):
        if (self.position or self.invalid or self.halted or now.time()>=s.ENTRY_END
                or len(self.trades)>=s.MAX_TRADES or (self.cooldown and now<self.cooldown)):
            return super().step(now,snap,votes,history,index)
        rows=snap["rows"]
        # Do not convert a conflicting multi-leg consensus into a single trade.
        if self.pending:
            leg=self.pending
            check(bool(history))
            q=rows[leg];previous=history[-1][1]
            eligible=(votes.get(leg,{}).get("candidate",False) and s.liquid(q)
                      and q["traded"]>previous["received"] and q["bid"]>=previous["rows"][leg]["bid"])
            if not eligible:
                return super().step(now,snap,votes,history,index)
            self.confirmations+=1
        else:
            choices=[k for k,v in votes.items() if v["candidate"] and s.liquid(rows[k])]
            if len(choices)!=1:
                return super().step(now,snap,votes,history,index)
            leg=choices[0]
            self.decisions+=1
        why=rejected(self.mode,entry_features(history,now,snap,leg))
        if why:
            self.reasons.update(why)
            if why==("HISTORY",):self.missing+=1
            else:self.rejected+=1
            self.pending=None
            return
        return super().step(now,snap,votes,history,index)


def account_result(account):
    r=account.result()
    pnls=[t[3] for t in account.trades]
    check(r["closed"]==len(pnls))
    check(not r["valid"] or r["net"]==sum(pnls))
    return dict(valid=r["valid"],closed=r["closed"],wins=sum(v>0 for v in pnls),
                losses=sum(v<0 for v in pnls),flat=sum(v==0 for v in pnls),
                net_paise=r["net"],fees_paise=r["fees"],drawdown_paise=r["drawdown"],
                positive_net_paise=sum(max(0,v) for v in pnls),
                negative_net_paise=sum(max(0,-v) for v in pnls),
                missing=r["missing"],rejected=r["rejected"],halted=r["halted"],
                veto_reasons=dict(getattr(account,"reasons",{})),
                decisions=getattr(account,"decisions",0),confirmations=getattr(account,"confirmations",0),
                unresolved=account.position is not None,
                by_leg={leg:sum(t[3] for t in account.trades if t[2]==leg) for leg in s.book.LEGS})


class Replay:
    def __init__(self):
        self.accounts={k:p.Account(k) if k not in RULES else Candidate(k) for k in NAMES}
        self.history=deque(maxlen=8192)
        self.index=0
        self.peak=s.INITIAL
        self.drawdown=0

    def event(self,snap,row):
        now=datetime.fromisoformat(snap["received"]) if snap else None
        if not snap or (self.history and now-self.history[-1][0]>timedelta(seconds=5)):
            self.history.clear()
            for acc in self.accounts.values():acc.pause()
            if not snap:return
        self.index+=1
        while self.history and now-self.history[0][0]>timedelta(seconds=20):self.history.popleft()
        for acc in self.accounts.values():acc.step(now,snap,row["votes"],self.history,self.index)
        # Verify actual reference at every quote, not just final P&L.
        a=self.accounts["reference"]
        check((a.cash,a.equity,a.fees,a.pending,len(a.trades),a.halted)==
              (row["cash"],row["equity"],row["fees"],row["pending"],row["closed"],row["halted"]))
        check((a.position[0] if a.position else None)==(row["position"] or {}).get("leg"))
        if row["equity"] is not None:
            self.peak=max(self.peak,row["equity"]);self.drawdown=max(self.drawdown,self.peak-row["equity"])
        self.history.append((now,snap))

    def finish(self,final):
        rows={key:account_result(acc) for key,acc in self.accounts.items()}
        ref=rows["reference"]
        check(ref["valid"] and ref["net_paise"]==final["net_paise"]
              and ref["fees_paise"]==final["fees_paise"] and ref["closed"]==final["closed"]
              and self.index==final["samples"] and ref["drawdown_paise"]==self.drawdown)
        return rows


def read_day(folder):
    record=acceptance.session_record(folder)
    replay=Replay()
    digest=sha256()
    with closing(sqlite3.connect((folder/"events.sqlite").as_uri()+"?mode=ro",uri=True)) as conn:
        for seq,kind,raw,saved in conn.execute("SELECT seq,kind,snapshot,report FROM events ORDER BY seq"):
            digest.update((w.encode([seq,kind,raw,saved])+"\n").encode())
            replay.event(json.loads(raw),json.loads(saved))
    check(digest.hexdigest()==record["event_sha256"])
    return dict(day=record["day"],eligible=record["eligible_full_session"],digest=record["event_sha256"],
                samples=record["samples"],missing_minutes=record["missing_minutes"],
                normal_end=record["normal_end"],gaps_over_5s=record["intervals_over_5s"],
                accounts=replay.finish(record))


def cohort(rows):
    # All candidates on the same days, never credit unresolved accounts as zero.
    common=[r for r in rows if all(r["accounts"][k]["valid"] for k in NAMES)]
    metrics={}
    for name in NAMES:
        items=[r["accounts"][name] for r in common]
        n=sum(x["closed"] for x in items);net=sum(x["net_paise"] for x in items)
        gain=sum(x["positive_net_paise"] for x in items);loss=sum(x["negative_net_paise"] for x in items)
        check(gain-loss==net)
        counts=Counter()
        for x in items:counts.update(x["veto_reasons"])
        metrics[name]=dict(closed=n,wins=sum(x["wins"] for x in items),losses=sum(x["losses"] for x in items),
                           net_paise=net if common else None,fees_paise=sum(x["fees_paise"] for x in items),
                           positive_day_count=sum(x["net_paise"]>0 for x in items),
                           days_with_trades=sum(x["closed"]>0 for x in items),
                           worst_day_paise=min((x["net_paise"] for x in items),default=None),
                           worst_day_drawdown_paise=max((x["drawdown_paise"] for x in items),default=None),
                           expectancy_paise_ratio=[net,n] if n else None,
                           profit_factor_ratio=[gain,loss] if loss else None,
                           delta_vs_reference_paise=net-sum(r["accounts"]["reference"]["net_paise"] for r in common) if common else None,
                           rejected=sum(x["rejected"] for x in items),missing=sum(x["missing"] for x in items),
                           veto_reasons=dict(counts),halted_days=sum(x["halted"] for x in items))
    return dict(days=len(rows),common_days=len(common),common_dates=[r["day"] for r in common],
                excluded_dates=[r["day"] for r in rows if r not in common],accounts=metrics)


def research_gate(block):
    """Fixed prospective evidence checks. Failure or success never selects a policy."""
    rows=block["accounts"];out={}
    for normal,stress in PAIRS:
        n,t=rows[normal],rows[stress]
        reasons=[]
        if block["common_days"]<DESIGN["research_min_full_days"]:reasons.append("MIN_COMMON_FULL_DAYS")
        if min(n["closed"],t["closed"])<DESIGN["research_min_closed"]:reasons.append("MIN_CLOSED_TRADES")
        if n["net_paise"] is None or n["net_paise"]<=0:reasons.append("NET_NOT_POSITIVE")
        if t["net_paise"] is None or t["net_paise"]<=0:reasons.append("STRESS_NET_NOT_POSITIVE")
        if n["delta_vs_reference_paise"] is None or n["delta_vs_reference_paise"]<=0:reasons.append("REFERENCE_NOT_BEATEN")
        if n["halted_days"] or t["halted_days"]:reasons.append("RISK_HALT_OBSERVED")
        out[normal]=dict(numeric_conditions_met=not reasons,reasons=reasons,
                         independent_holdout_proven=False,owner_review_required=True,promotion=False)
    return out


def report(root,detail=False):
    with (root/"owner.lock").open("rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        rows=[];excluded=[]
        for item in sorted(root.iterdir()):
            try:
                if date.fromisoformat(item.name).isoformat()!=item.name:continue
            except ValueError:continue
            try:rows.append(read_day(evidence.select_folder(root,item.name)))
            except Exception:excluded.append(item.name)
        eligible=[r for r in rows if r["eligible"]]
        partial=[r for r in rows if not r["eligible"]]
        prospective=[r for r in eligible if r["day"]>DESIGN["discovery_through"]]
        historical=[r for r in eligible if r["day"]<=DESIGN["discovery_through"]]
        future=cohort(prospective)
        return dict(design=DESIGN,design_sha256=DESIGN_SHA256,partial=cohort(partial),
                    historical_eligible=cohort(historical),prospective_eligible=future,
                    prospective_gate=research_gate(future),
                    days=rows if detail else [{k:v for k,v in r.items() if k!="accounts"} for r in rows],
                    excluded_days=excluded,required_readiness_full_days=3,eligible_days=len(eligible),
                    independent_holdout_proven=False,market_regime_verified=False,predictive_edge_proven=False,
                    research_only=True,policy_selected=False,weights_changed=False,broker_orders=0,
                    paper_only=True,promotion=False)


def compact(result):
    """Phone-friendly report; detailed cohort and daily reasons remain available."""
    fields=("closed","wins","net_paise","fees_paise","delta_vs_reference_paise",
            "worst_day_drawdown_paise","rejected","missing")
    def section(block):
        return dict(days=block["days"],common_days=block["common_days"],
                    excluded_dates=block["excluded_dates"],
                    accounts={k:{f:v[f] for f in fields} for k,v in block["accounts"].items()}
                    if block["common_days"] else None)
    return dict(design_sha256=result["design_sha256"],eligible_days=result["eligible_days"],
                partial=section(result["partial"]),
                historical_eligible=section(result["historical_eligible"]),
                prospective_eligible=section(result["prospective_eligible"]),
                prospective_gate=result["prospective_gate"],excluded_days=result["excluded_days"],
                independent_holdout_proven=False,predictive_edge_proven=False,
                policy_selected=False,weights_changed=False,promotion=False,broker_orders=0,paper_only=True)


def main():
    import resource
    os.umask(0o077);resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=Path.cwd()/"sessions"
    try:
        args=sys.argv[1:]
        if args==["--candidate-design"]:
            result=dict(design=DESIGN,design_sha256=DESIGN_SHA256,rules=RULES,promotion=False,broker_orders=0)
        elif args in (["--candidate-study"],["--candidate-detail"]):
            result=report(root,args==["--candidate-detail"])
            if args==["--candidate-study"]:result=compact(result)
        else:raise ValueError()
        print("PAPER CANDIDATE 365",json.dumps(result,sort_keys=True,allow_nan=False));return 0
    except (Exception,KeyboardInterrupt):
        print("PAPER CANDIDATE 365 UNVERIFIED | no orders, restart or promotion")
        return 1
