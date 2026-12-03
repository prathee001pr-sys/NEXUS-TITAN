"""Fixed retrospective SMA directional diagnostic on unverified legacy labels.

Same mathematical 5/10 SMA rule as the baseline signal engine, exact Decimal
comparisons like Stage60. Not Stage59 ingestion, trained/OOS acceptance, or P&L.
"""
from datetime import date
from decimal import Context, Decimal, localcontext

from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked, fetch_pinned_text
from nexus_titan.data.remote_history_monthly import _preflight, _group, EXPECTED_LABELS


def _counts():
    return dict(candidate_labels=0,directional_predictions=0,correct_directions=0,
                neutral_signals=0,flat_target_misses=0,persistence_correct=0)


def _sign(x):
    return (x>0)-(x<0)


def _score(rows):
    counts=_counts()
    prices=[p for _,p in rows]
    with localcontext(Context(prec=40)):
        for origin in range(9,len(prices)-1):
            counts["candidate_labels"]+=1
            fast=sum(prices[origin-4:origin+1])*10
            slow=sum(prices[origin-9:origin+1])*5
            prediction=_sign(fast-slow)
            if not prediction:
                counts["neutral_signals"]+=1
                continue
            actual=_sign(prices[origin+1]-prices[origin])
            previous=_sign(prices[origin]-prices[origin-1])
            counts["directional_predictions"]+=1
            counts["correct_directions"]+=int(actual==prediction)
            counts["flat_target_misses"]+=int(actual==0)
            # Same prediction opportunities; a flat persistence signal is a miss.
            counts["persistence_correct"]+=int(previous!=0 and previous==actual)
    return counts


def _rates(c):
    n=c["directional_predictions"]
    return dict(c,hit_rate=c["correct_directions"]/n if n else None,
                persistence_hit_rate=c["persistence_correct"]/n if n else None,
                prediction_coverage=n/c["candidate_labels"] if c["candidate_labels"] else None)


def diagnose_month(partitions,*,month):
    if (type(partitions) is not tuple or len(partitions)!=2
            or any(type(p) is not tuple or len(p)!=2 for p in partitions)):
        raise RemoteHistoryBlocked("Two immutable pinned source pairs required")
    specs=tuple(p[0] for p in partitions)
    _preflight(specs,month)
    (a,ga),(b,gb)=(_group(s,raw,month,close_type=Decimal) for s,raw in partitions)
    totals=[_counts(),_counts()]
    sessions=[]
    for day in sorted(set(ga)|set(gb)):
        rows=(ga.get(day,[]),gb.get(day,[]))
        if any(tuple(t for t,_ in series)!=EXPECTED_LABELS for series in rows):
            sessions.append({"date":day.isoformat(),"status":"EXCLUDED_INCOMPLETE_PROFILE"})
            continue
        results=[]
        for i,series in enumerate(rows):
            c=_score(series)
            for k,v in c.items():
                totals[i][k]+=v
            results.append(dict(symbol=specs[i].symbol,**_rates(c)))
        sessions.append({"date":day.isoformat(),"status":"MATCHED_SOURCE_PROFILE","series":results})
    return {
        "schema":"titan.remote-history.fixed-directional.v1",
        "status":"RETROSPECTIVE_UNVERIFIED_LABEL_DIAGNOSTIC_ONLY",
        "month":month.isoformat(),"fast_bars":5,"slow_bars":10,"target_horizon_labels":1,
        "source_rows":a["source_rows"]+b["source_rows"],
        "source_sha256":[a["sha256"],b["sha256"]],
        "matched_dates":sum(s["status"]=="MATCHED_SOURCE_PROFILE" for s in sessions),
        "excluded_dates":sum(s["status"]!="MATCHED_SOURCE_PROFILE" for s in sessions),
        "series":[dict(symbol=s.symbol,**_rates(c)) for s,c in zip(specs,totals)],
        "sessions":sessions,"parameters_trained":False,"independent_holdout_verified":False,
        "exchange_history_authenticated":False,"contract_identity_verified":False,
        "calendar_coverage_verified":False,"timestamp_semantics_verified":False,
        "license_verified":False,"execution_costs_verified":False,
        "real_fo_backtest_verified":False,"strategy_performance_verified":False,
        "strategy_promotion_authorized":False,"paper_order_authorized":False,
        "live_trading_authorized":False,"broker_orders_transmitted":0,
    }


def fetch_and_diagnose_month(specs,*,month,allow_network=False):
    if allow_network is not True:
        raise RemoteHistoryBlocked("Explicit read-only network opt-in required")
    _preflight(specs,month)
    return diagnose_month(tuple((s,fetch_pinned_text(s,allow_network=True)) for s in specs),
                          month=month)
