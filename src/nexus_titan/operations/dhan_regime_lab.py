"""Offline, fixed-rule index direction research. Never a trading recommendation."""
from collections import defaultdict
from datetime import datetime, time
from decimal import Decimal as D
import json
from pathlib import Path
import sys

from nexus_titan.data.dhan_history_batch import load_archive
from nexus_titan.data.dhan_intelligence import INDEX, require
from nexus_titan.data.kite_readonly import IST

HORIZONS=(5,15,30)
FEATURES=("sma20","momentum5","momentum15","momentum30","multi")
RULES=FEATURES+("cross_index","always_up","always_down")
MIN_COMMON_DAYS=15


def sign(value):
    return (value>0)-(value<0)


def direction_features(closes,i):
    """At the opening of minute i, only closed candles before i may be used."""
    require(31<=i<=len(closes))
    prev=closes[i-1]
    sma=sign(prev*20-sum(closes[i-20:i]))
    momentum=[sign(prev-closes[i-1-w]) for w in (5,15,30)]
    consensus=momentum[0] if all(x==momentum[0] for x in momentum) else 0
    return dict(zip(FEATURES,(sma,*momentum,consensus)))


def full_days(book):
    by_day=defaultdict(dict)
    for stamp,row in book.items():
        dt=datetime.fromtimestamp(stamp,IST)
        by_day[dt.date()][stamp]=row
    complete={}
    excluded=[]
    for day,rows in sorted(by_day.items()):
        first=int(datetime.combine(day,time(9,15),IST).timestamp())
        grid=[first+60*i for i in range(375)]
        if set(rows)!=set(grid):
            excluded.append((day.isoformat(),len(rows)))
        else:
            complete[day]=[rows[t] for t in grid]
    return complete,excluded


def split_days(days):
    require(len(days)>=MIN_COMMON_DAYS and days==sorted(set(days)))
    a,b=3*len(days)//5,4*len(days)//5
    return {"development":days[:a],"validation":days[a:b],"holdout":days[b:]}


def metric():
    return {"opportunities":0,"calls":0,"higher_or_lower_correct":0,"wrong":0,"flat_target":0}


def score(row,call,target):
    row["opportunities"]+=1
    if call:
        row["calls"]+=1
        if target==call:
            row["higher_or_lower_correct"]+=1
        elif target==0:
            row["flat_target"]+=1
        else:
            row["wrong"]+=1


def study(books):
    require(set(books)==set(INDEX))
    per_symbol={s:full_days(books[s]) for s in INDEX}
    days=sorted(set.intersection(*(set(x[0]) for x in per_symbol.values())))
    splits=split_days(days)
    output={}
    for fold,dates in splits.items():
        scores={s:{str(h):{rule:metric() for rule in RULES} for h in HORIZONS} for s in INDEX}
        for day in dates:
            bars={s:per_symbol[s][0][day] for s in INDEX}
            closes={s:[D(str(r[3])) for r in bars[s]] for s in INDEX}
            # Every rule sees the same opportunities, uses the same causal cutoff,
            # and never crosses a session boundary. No parameter tuning.
            for i in range(31,375-min(HORIZONS)+1):
                f={s:direction_features(closes[s],i) for s in INDEX}
                values=[x["multi"] for x in f.values()]
                shared=values[0] if values[0]==values[1] else 0
                for s in INDEX:
                    calls=dict(f[s],cross_index=shared,always_up=1,always_down=-1)
                    for h in HORIZONS:
                        if i+h>375:
                            continue
                        target=sign(closes[s][i+h-1]-D(str(bars[s][i][0])))
                        for rule,value in calls.items():
                            score(scores[s][str(h)][rule],value,target)
        output[fold]=dict(days=len(dates),first=dates[0].isoformat(),last=dates[-1].isoformat(),scores=scores)
    return dict(status="RESEARCH_ONLY",common_complete_days=len(days),
                excluded_short={s:[dict(day=d,rows=n) for d,n in x[1]] for s,x in per_symbol.items()},
                excluded_unpaired_full={s:len(x[0])-len(days) for s,x in per_symbol.items()},
                splits=output,features="past completed index closes only",
                target="index open to horizon-end close direction, not option returns",
                promotion=False,broker_orders=0,research_only=True)


def review(root):
    audit,books,digest=load_archive(root)
    require(audit["status"]=="PASS")
    result=study(books)
    return dict(archive_digest=digest,archive_audit=audit,**result)


def main():
    if len(sys.argv)!=1:
        print("TITAN 291 | no arguments permitted")
        return 1
    try:
        result=review(Path.home()/"titan-research"/"history286")
        print("AUDIT",json.dumps(result["archive_audit"],sort_keys=True))
        print("METRICS calls/correct/opportunities; overlapping horizons, not independent trades")
        print("DATASET",json.dumps({k:v for k,v in result.items() if k not in ("splits","archive_audit")},sort_keys=True))
        # Compact per-fold rows, no market prices, account data or raw candles.
        for fold,x in result["splits"].items():
            print(fold.upper(),x["days"],x["first"],x["last"])
            for s, horizons in x["scores"].items():
                for h, scores in horizons.items():
                    # calls/hits/opportunities in fixed RULES order.
                    print(s,h,"min", " ".join(f'{r}={v["calls"]}/{v["higher_or_lower_correct"]}/{v["opportunities"]}' for r,v in scores.items()))
        print("TITAN 291 | index direction research only | no option returns | no promotion | 0 broker orders")
        return 0
    except (Exception,KeyboardInterrupt):
        print("TITAN 291 | research blocked: archive integrity or insufficient common complete days | 0 broker orders")
        return 1
