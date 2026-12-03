"""Bounded monthly observed-label research, never a trading calendar or feed."""
from __future__ import annotations

import csv
from datetime import date, datetime
import io
import math

from nexus_titan.data.remote_history_inspection import (
    GitHubTextPartition, RemoteHistoryBlocked, audit_text_partition,
    fetch_pinned_text,
)

MAX_PAYLOAD=8*1024*1024
EXPECTED_LABELS=tuple(f"{m//60:02d}:{m%60:02d}" for m in range(9*60+16,15*60+31))
PROFILES=(("NIFTY_F1","BANKNIFTY_F1"),("NIFTY","BANKNIFTY"))


def _preflight(specs,month):
    if (type(month) is not date or month.day!=1 or type(specs) is not tuple
            or len(specs)!=2 or any(type(s) is not GitHubTextPartition for s in specs)):
        raise RemoteHistoryBlocked("Explicit month start and two typed partitions required")
    a,b=specs
    for s in specs:
        s.__post_init__()
    if ((a.symbol,b.symbol) not in PROFILES or a.repository.lower()!=b.repository.lower()
            or a.revision!=b.revision or a.path==b.path
            or a.byte_count+b.byte_count>MAX_PAYLOAD):
        raise RemoteHistoryBlocked("Unmatched monthly source identity or payload budget")


def _group(spec,raw,month,*,close_type=float):
    audit=audit_text_partition(spec,raw)
    groups={}
    for row in csv.reader(io.StringIO(raw.decode("ascii")),strict=True):
        d=datetime.strptime(row[1],"%Y%m%d").date()
        if (d.year,d.month)!=(month.year,month.month):
            raise RemoteHistoryBlocked("Source contains data outside declared month")
        group=groups.setdefault(d,[])
        group.append((row[2],close_type(row[6])))
    return audit,groups


def _returns(rows):
    return [math.log(b[1]/a[1]) for a,b in zip(rows,rows[1:])]


def _correlation(a,b):
    if len(a)!=len(b) or len(a)<2:
        return None
    ma=math.fsum(a)/len(a)
    mb=math.fsum(b)/len(b)
    x=[v-ma for v in a]
    y=[v-mb for v in b]
    den=math.sqrt(math.fsum(v*v for v in x)*math.fsum(v*v for v in y))
    return None if not den else max(-1.0,min(1.0,math.fsum(i*j for i,j in zip(x,y))/den))


def describe_month(partitions,*,month):
    """Audit all dates in both exact byte-pinned files, never silently fill gaps.

    The explicit 09:16–15:30 label grid is a source profile only. A missing
    date in both files cannot be identified without a verified calendar.
    Only complete paired observed dates contribute within-day changes.
    """
    if (type(partitions) is not tuple or len(partitions)!=2
            or any(type(p) is not tuple or len(p)!=2 for p in partitions)):
        raise RemoteHistoryBlocked("Two immutable pinned source pairs required")
    specs=tuple(p[0] for p in partitions)
    _preflight(specs,month)
    (a,ga),(b,gb)=(_group(s,raw,month) for s,raw in partitions)
    days=[]
    pool_a=[]
    pool_b=[]
    for day in sorted(set(ga)|set(gb)):
        ra=ga.get(day,[])
        rb=gb.get(day,[])
        la=tuple(x[0] for x in ra)
        lb=tuple(x[0] for x in rb)
        complete=la==lb==EXPECTED_LABELS
        entry={"date":day.isoformat(),"left_rows":len(ra),"right_rows":len(rb),
               "left_missing_expected_labels":len(set(EXPECTED_LABELS)-set(la)),
               "right_missing_expected_labels":len(set(EXPECTED_LABELS)-set(lb)),
               "left_outside_profile_labels":len(set(la)-set(EXPECTED_LABELS)),
               "right_outside_profile_labels":len(set(lb)-set(EXPECTED_LABELS)),
               "status":"MATCHED_SOURCE_PROFILE" if complete else "EXCLUDED_INCOMPLETE_PROFILE",
               "paired_returns":0,"correlation":None}
        if complete:
            xa,xb=_returns(ra),_returns(rb)
            pool_a.extend(xa)
            pool_b.extend(xb)
            entry["paired_returns"]=len(xa)
            entry["correlation"]=_correlation(xa,xb)
        days.append(entry)
    return {
        "schema":"titan.remote-history.monthly-descriptive.v1",
        "status":"UNVERIFIED_SOURCE_DESCRIPTIVE_ONLY",
        "month":month.isoformat(),"expected_source_label_count":len(EXPECTED_LABELS),
        "source_rows":a["source_rows"]+b["source_rows"],
        "left":a,"right":b,"observed_dates":len(days),
        "matched_profile_dates":sum(d["status"]=="MATCHED_SOURCE_PROFILE" for d in days),
        "excluded_dates":sum(d["status"]!="MATCHED_SOURCE_PROFILE" for d in days),
        "paired_within_day_returns":len(pool_a),
        "pooled_within_day_correlation":_correlation(pool_a,pool_b),
        "dates":days,"calendar_coverage_verified":False,
        "timestamp_semantics_verified":False,"contract_identity_verified":False,
        "exchange_history_authenticated":False,"license_verified":False,
        "strategy_performance_verified":False,"eligible_for_stage59":False,
        "paper_order_authorized":False,"live_trading_authorized":False,
        "broker_orders_transmitted":0,
    }


def fetch_and_describe_month(specs,*,month,allow_network=False):
    if allow_network is not True:
        raise RemoteHistoryBlocked("Explicit read-only network opt-in required")
    _preflight(specs,month)
    return describe_month(tuple((s,fetch_pinned_text(s,allow_network=True))
                                for s in specs),month=month)
