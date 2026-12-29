"""366–375: liquidity-veto attribution and causal sensitivity replay, offline only."""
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
from nexus_titan.operations import (dhan_candidate365 as old, dhan_signal340 as labels,
    dhan_strategy as s, dhan_portfolio as p, dhan_evidence as e, dhan_acceptance as a,
    dhan_session_watch as w)

DESIGN=dict(version=375,discovery_through="2026-12-29",prior_max=8,prior_min=4,
            history_seconds=15,spread_floor_bps=10,spread_cap_bps=30,
            depth_floor_lots=1,depth_cap_lots=2,spread_percentile=75,depth_percentile=25,
            cost_fraction=[1,2],stress_extra=5,min_full_days=3,min_closed=10)
# Ablations and fixed robustness hypotheses, not tuned from the four partial days.
RULES={
    "depth_only375":("depth",False,0),
    "spread_only375":("spread",False,0),
    "one_lot375":("one_lot",False,0),
    "rolling_liq375":("rolling",False,0),
    "rolling_cost375":("rolling_cost",False,0),
    "rolling_joint375":("rolling_joint",True,0),
    "rolling_joint_stress375":("rolling_joint",True,5),
}
NAMES=("reference","reference_stress","flat",*RULES)
FROZEN=sha256(w.encode(dict(design=DESIGN,rules=RULES)).encode()).hexdigest()


def percentile(xs,q):
    check(bool(xs) and 1<=q<=100)
    return sorted(xs)[(len(xs)*q+99)//100-1]


def spread_bps(q):
    check(q["bid"]>0 and q["ask"]>=q["bid"])
    return ((q["ask"]-q["bid"])*10000+q["bid"]-1)//q["bid"]


def depth_lots(q):
    check(q["lot"]>0)
    return min(q["buy_qty"],q["sell_qty"])//q["lot"]


def features(history,now,snap,leg):
    """Thresholds are derived exclusively from earlier accepted quotes."""
    check(leg in s.book.LEGS)
    past=list(history)[-DESIGN["prior_max"]:]
    check(all(t<now for t,_ in past))
    past=[(t,v) for t,v in past if now-t<=timedelta(seconds=DESIGN["history_seconds"])]
    fixed=old.entry_features(past,now,snap,leg)
    if fixed is None:return None
    if fixed.get("unpriceable"):return dict(unpriceable=True)
    q=snap["rows"][leg]
    prev=past[-1][1]["rows"][leg]
    current=(prev,q)
    one=all(depth_lots(v)>=1 and s.liquid(v) and spread_bps(v)<=DESIGN["spread_cap_bps"] for v in current)
    adaptive=None
    spread_cap=depth_min=None
    if len(past)>=DESIGN["prior_min"]:
        rows=[v["rows"][leg] for _,v in past]
        spread_cap=max(DESIGN["spread_floor_bps"],min(DESIGN["spread_cap_bps"],
                         percentile([spread_bps(v) for v in rows],DESIGN["spread_percentile"])))
        depth_min=max(DESIGN["depth_floor_lots"],min(DESIGN["depth_cap_lots"],
                        percentile([depth_lots(v) for v in rows],DESIGN["depth_percentile"])))
        adaptive=one and all(spread_bps(v)<=spread_cap and depth_lots(v)>=depth_min for v in current)
    return dict(fixed,one_lot=one,rolling=adaptive,rolling_spread_cap_bps=spread_cap,
                rolling_depth_min_lots=depth_min,
                half_cost=2*fixed["movement_paise"]>=fixed["stressed_hurdle_paise"])


def veto(mode,f):
    if f is None:return ("HISTORY",)
    if f.get("unpriceable"):return ("UNPRICEABLE",)
    keys={"depth":("depth",),"spread":("tight",),"one_lot":("one_lot",),
          "rolling":("rolling",),"rolling_cost":("rolling","half_cost"),
          "rolling_joint":("rolling","half_cost","regime")}[mode]
    if any(f[k] is None for k in keys):return ("ROLLING_WARMUP",)
    return tuple(k.upper() for k in keys if not f[k])


class Candidate(p.Account):
    def __init__(self,name):
        self.mode,adaptive,extra=RULES[name]
        super().__init__("protect" if adaptive else "reference")
        self.adaptive=adaptive;self.extra=extra;self.filter=None
        self.reasons=Counter();self.decisions=0;self.confirmations=0

    def step(self,now,snap,votes,history,index):
        if (self.position or self.halted or self.invalid or now.time()>=s.ENTRY_END
                or len(self.trades)>=s.MAX_TRADES or (self.cooldown and now<self.cooldown)):
            return super().step(now,snap,votes,history,index)
        rows=snap["rows"]
        if self.pending:
            leg=self.pending;check(bool(history));q=rows[leg];previous=history[-1][1]
            if not (votes.get(leg,{}).get("candidate",False) and s.liquid(q)
                    and q["traded"]>previous["received"] and q["bid"]>=previous["rows"][leg]["bid"]):
                return super().step(now,snap,votes,history,index)
            self.confirmations+=1
        else:
            choices=[k for k,v in votes.items() if v["candidate"] and s.liquid(rows[k])]
            if len(choices)!=1:return super().step(now,snap,votes,history,index)
            leg=choices[0];self.decisions+=1
        why=veto(self.mode,features(history,now,snap,leg))
        if why:
            self.reasons.update(why)
            if why in (("HISTORY",),("ROLLING_WARMUP",)):self.missing+=1
            else:self.rejected+=1
            self.pending=None
            return
        return super().step(now,snap,votes,history,index)


class Replay(old.Replay):
    def __init__(self):
        super().__init__()
        self.accounts={k:Candidate(k) if k in RULES else p.Account(k) for k in NAMES}


FUNNEL_KEYS=("evaluations","no_signal","base_spread_veto","ambiguous","unique",
             "missing_history","unpriceable","feature_ready","strict_depth_fail",
             "strict_spread_fail","strict_both_fail","strict_liquidity_pass",
             "rolling_warmup","rolling_pass","rolling_fail","half_cost_pass","regime_pass")

def empty_funnel():
    return {k:0 for k in FUNNEL_KEYS}


def funnel_event(row,snap,history,counts):
    now=datetime.fromisoformat(snap["received"])
    if now.time()>=s.ENTRY_END:return
    counts["evaluations"]+=1
    raw=[k for k,v in row["votes"].items() if v["candidate"]]
    choices=[k for k in raw if s.liquid(snap["rows"][k])]
    if not raw:counts["no_signal"]+=1;return
    if not choices:counts["base_spread_veto"]+=1;return
    if len(choices)!=1:counts["ambiguous"]+=1;return
    counts["unique"]+=1
    f=features(history,now,snap,choices[0])
    if f is None:counts["missing_history"]+=1;return
    if f.get("unpriceable"):counts["unpriceable"]+=1;return
    counts["feature_ready"]+=1
    counts["strict_depth_fail"]+=not f["depth"]
    counts["strict_spread_fail"]+=not f["tight"]
    counts["strict_both_fail"]+=not f["depth"] and not f["tight"]
    counts["strict_liquidity_pass"]+=f["liquidity"]
    counts["rolling_warmup"]+=f["rolling"] is None
    counts["rolling_pass"]+=f["rolling"] is True
    counts["rolling_fail"]+=f["rolling"] is False
    counts["half_cost_pass"]+=f["half_cost"]
    counts["regime_pass"]+=f["regime"]


def validate_funnel(c):
    check(c["evaluations"]==sum(c[k] for k in ("no_signal","base_spread_veto","ambiguous","unique")))
    check(c["unique"]==sum(c[k] for k in ("missing_history","unpriceable","feature_ready")))
    check(c["feature_ready"]==c["strict_depth_fail"]+c["strict_spread_fail"]-c["strict_both_fail"]+c["strict_liquidity_pass"])
    check(c["feature_ready"]==sum(c[k] for k in ("rolling_warmup","rolling_pass","rolling_fail")))
    return c


def read_day(folder):
    record=a.session_record(folder)
    replay=Replay();counts=empty_funnel();digest=sha256()
    with closing(sqlite3.connect((folder/"events.sqlite").as_uri()+"?mode=ro",uri=True)) as db:
        for seq,kind,raw,saved in db.execute("SELECT seq,kind,snapshot,report FROM events ORDER BY seq"):
            digest.update((w.encode([seq,kind,raw,saved])+"\n").encode())
            snap,row=json.loads(raw),json.loads(saved)
            if snap is not None:
                now=datetime.fromisoformat(snap["received"])
                history=replay.history
                if history and now-history[-1][0]>timedelta(seconds=5):history=deque()
                funnel_event(row,snap,history,counts)
            replay.event(snap,row)
    check(digest.hexdigest()==record["event_sha256"])
    return dict(day=record["day"],eligible=record["eligible_full_session"],digest=record["event_sha256"],
                samples=record["samples"],accounts=replay.finish(record),funnel=validate_funnel(counts))


def pair_summary(rows,name,reference):
    """A pair-specific date set; never use a different reference denominator."""
    common=[r for r in rows if r["accounts"][name]["valid"] and r["accounts"][reference]["valid"]]
    items=[r["accounts"][name] for r in common]
    base=[r["accounts"][reference] for r in common]
    n=sum(x["closed"] for x in items);net=sum(x["net_paise"] for x in items)
    ref=sum(x["net_paise"] for x in base)
    gains=sum(x["positive_net_paise"] for x in items);loss=sum(x["negative_net_paise"] for x in items)
    check(gains-loss==net)
    reasons=Counter()
    for q in items:reasons.update(q["veto_reasons"])
    return dict(common_days=len(common),dates=[r["day"] for r in common],
                excluded_dates=[r["day"] for r in rows if r not in common],reference=reference,
                closed=n,wins=sum(q["wins"] for q in items),net_paise=net if common else None,
                reference_net_paise=ref if common else None,delta_paise=net-ref if common else None,
                fees_paise=sum(q["fees_paise"] for q in items),halted_days=sum(q["halted"] for q in items),
                max_day_drawdown_paise=max((q["drawdown_paise"] for q in items),default=None),
                expectancy_paise_ratio=[net,n] if n else None,profit_factor_ratio=[gains,loss] if loss else None,
                veto_reasons=dict(reasons),missing=sum(q["missing"] for q in items))


def cohort(rows):
    f=empty_funnel()
    for r in rows:
        for key in f:f[key]+=r["funnel"][key]
    return dict(days=len(rows),funnel=validate_funnel(f),
                pairs={k:pair_summary(rows,k,"reference_stress" if k.endswith("stress375") else "reference")
                       for k in ("flat",*RULES)})


def gate(rows):
    # Nominal, stress and both references must be valid on identical dates.
    keys=("rolling_joint375","rolling_joint_stress375","reference","reference_stress")
    common=[r for r in rows if all(r["accounts"][k]["valid"] for k in keys)]
    n=pair_summary(common,keys[0],keys[2]);t=pair_summary(common,keys[1],keys[3])
    reasons=[]
    if len(common)<DESIGN["min_full_days"]:reasons.append("MIN_COMMON_FULL_DAYS")
    if min(n["closed"],t["closed"])<DESIGN["min_closed"]:reasons.append("MIN_CLOSED")
    for label,z in (("NOMINAL",n),("STRESS",t)):
        if z["net_paise"] is None or z["net_paise"]<=0:reasons.append(label+"_NET_NOT_POSITIVE")
        if z["delta_paise"] is None or z["delta_paise"]<=0:reasons.append(label+"_REFERENCE_NOT_BEATEN")
        if z["halted_days"]:reasons.append(label+"_RISK_HALT")
    return dict(common_dates=[r["day"] for r in common],numeric_conditions_met=not reasons,reasons=reasons,
                independent_holdout_proven=False,owner_review_required=True,promotion=False)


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
        partial=[r for r in rows if not r["eligible"]]
        historical=[r for r in rows if r["eligible"] and r["day"]<=DESIGN["discovery_through"]]
        prospective=[r for r in rows if r["eligible"] and r["day"]>DESIGN["discovery_through"]]
        return dict(design_sha256=FROZEN,partial=cohort(partial),historical_eligible=cohort(historical),
                    prospective_eligible=cohort(prospective),prospective_gate=gate(prospective),
                    days=rows if detail else len(rows),excluded_days=excluded,eligible_days=len(historical)+len(prospective),
                    funnel_scope="unique base-liquid quote evaluations, not trade counts; account state ignored",
                    independent_holdout_proven=False,predictive_edge_proven=False,policy_selected=False,
                    weights_changed=False,actual_feed_repaired=False,paper_only=True,broker_orders=0,promotion=False)


def compact(r):
    out={k:v for k,v in r.items() if k not in ("partial","historical_eligible","prospective_eligible")}
    fields=("common_days","closed","wins","net_paise","reference_net_paise","delta_paise","max_day_drawdown_paise")
    for k in ("partial","historical_eligible","prospective_eligible"):
        block=r[k]
        out[k]=dict(days=block["days"],funnel=block["funnel"] if block["days"] else None,
                    pairs={name:{field:z[field] for field in fields} for name,z in block["pairs"].items()} if block["days"] else None)
    return out


def main():
    import resource
    os.umask(0o077);resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=Path.cwd()/"sessions"
    try:
        args=sys.argv[1:]
        if args==["--sensitivity-design"]:
            result=dict(design=DESIGN,design_sha256=FROZEN,rules=RULES,broker_orders=0,promotion=False)
        elif args in (["--sensitivity"],["--sensitivity-detail"],["--filter-audit"]):
            result=report(root,args==["--sensitivity-detail"])
            if args==["--sensitivity"]:result=compact(result)
            elif args==["--filter-audit"]:
                result=dict(design_sha256=FROZEN,partial=result["partial"]["funnel"],
                            prospective=result["prospective_eligible"]["funnel"],excluded_days=result["excluded_days"],
                            eligible_days=result["eligible_days"],funnel_scope=result["funnel_scope"],
                            policy_selected=False,broker_orders=0,promotion=False)
        else:raise ValueError()
        print("PAPER SENSITIVITY 375",json.dumps(result,sort_keys=True,allow_nan=False));return 0
    except (Exception,KeyboardInterrupt):
        print("PAPER SENSITIVITY 375 UNVERIFIED | no restart or strategy promotion")
        return 1
