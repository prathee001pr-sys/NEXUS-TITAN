"""Descriptive research of pinned legacy OHLC labels, not tradeable contracts.

No orders, strategy selection, synthetic fills, annualization, or promotion.
Exact matching source labels are not proof of synchronized exchange time.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
import io
import math

from nexus_titan.data.remote_history_inspection import (
    GitHubTextPartition, RemoteHistoryBlocked, audit_text_partition,
    fetch_pinned_text,
)

MAX_FILES=3
MAX_PAYLOAD_BYTES=8*1024*1024


def _preflight(specs,session_date):
    if type(session_date) is not date or type(specs) is not tuple or not 1<=len(specs)<=MAX_FILES:
        raise RemoteHistoryBlocked("Explicit date and bounded immutable partition set required")
    seen=set()
    symbols=set()
    total=0
    for spec in specs:
        if type(spec) is not GitHubTextPartition:
            raise RemoteHistoryBlocked("Typed partition required")
        spec.__post_init__()
        key=(spec.repository.lower(),spec.revision,spec.path)
        if key in seen or spec.symbol in symbols:
            raise RemoteHistoryBlocked("Duplicate partition or source label")
        seen.add(key)
        symbols.add(spec.symbol)
        total+=spec.byte_count
    if total>MAX_PAYLOAD_BYTES:
        raise RemoteHistoryBlocked("Aggregate descriptive payload exceeds budget")


def _series(spec,raw,session_date):
    audit=audit_text_partition(spec,raw,session_date=session_date)
    if audit["within_day_missing_minutes"] or audit["selected_rows"]<3:
        raise RemoteHistoryBlocked("Contiguous series of at least three labels required")
    labels=[]
    closes=[]
    high=[]
    low=[]
    volume=[]
    for row in csv.reader(io.StringIO(raw.decode("ascii")),strict=True):
        stamp=datetime.strptime(row[1]+row[2],"%Y%m%d%H:%M")
        if stamp.date()!=session_date:
            continue
        labels.append(stamp)
        high.append(float(row[4]))
        low.append(float(row[5]))
        closes.append(float(row[6]))
        volume.append(int(row[7]) if len(row)>=8 else None)
    if any(b-a!=timedelta(minutes=1) for a,b in zip(labels,labels[1:])):
        raise RemoteHistoryBlocked("Missing or inconsistent minute labels")
    returns=[math.log(b/a) for a,b in zip(closes,closes[1:])]
    mean=math.fsum(returns)/len(returns)
    centered=[v-mean for v in returns]
    variance=math.fsum(v*v for v in centered)/(len(returns)-1)
    summary={
        "symbol":spec.symbol,"source_sha256":audit["sha256"],
        "rows":len(labels),"first_label":labels[0].isoformat(),
        "last_label":labels[-1].isoformat(),
        "first_close":closes[0],"last_close":closes[-1],
        "observed_high":max(high),"observed_low":min(low),
        "first_to_last_close_change_pct":(closes[-1]/closes[0]-1)*100,
        "minute_log_return_sample_std_bps":math.sqrt(variance)*10000,
        "zero_reported_volume_rows":volume.count(0),
        "reported_volume_field_sum":sum(volume) if None not in volume else None,
        "rows_missing_volume":volume.count(None),
    }
    return labels,centered,summary


def describe_pinned_session(partitions,*,session_date):
    """Require complete byte-verified samples and exactly equal labels across files.

    partitions is a bounded tuple of (pinned spec, exact immutable bytes).
    Volumes are source field sums only; units and semantics are unverified.
    """
    if (type(partitions) is not tuple or not 1<=len(partitions)<=MAX_FILES
            or any(type(p) is not tuple or len(p)!=2 for p in partitions)):
        raise RemoteHistoryBlocked("Typed immutable source pairs required")
    _preflight(tuple(p[0] for p in partitions),session_date)
    rows=[_series(spec,raw,session_date) for spec,raw in partitions]
    if any(v[0]!=rows[0][0] for v in rows[1:]):
        raise RemoteHistoryBlocked("Source minute labels do not align exactly")
    pairs=[]
    for i,(labels,a,left) in enumerate(rows):
        for _,b,right in rows[i+1:]:
            denominator=math.sqrt(math.fsum(v*v for v in a)*math.fsum(v*v for v in b))
            correlation=None if denominator==0 else max(-1.0,min(1.0,
                math.fsum(x*y for x,y in zip(a,b))/denominator))
            pairs.append({"left":left["symbol"],"right":right["symbol"],
                          "matched_labels":len(labels),"paired_returns":len(a),
                          "pearson_log_return_correlation":correlation})
    return {
        "schema":"titan.remote-history.descriptive-session.v1",
        "status":"UNVERIFIED_SOURCE_DESCRIPTIVE_ONLY",
        "session_date":session_date.isoformat(),"series":[r[2] for r in rows],
        "pairs":pairs,"timestamp_semantics_verified":False,
        "exchange_history_authenticated":False,"contract_identity_verified":False,
        "volume_semantics_verified":False,"license_verified":False,
        "strategy_performance_verified":False,"eligible_for_stage59":False,
        "paper_order_authorized":False,"live_trading_authorized":False,
        "broker_orders_transmitted":0,
    }


def fetch_and_describe_session(specs,*,session_date,allow_network=False):
    if allow_network is not True:
        raise RemoteHistoryBlocked("Explicit read-only network opt-in required")
    _preflight(specs,session_date)
    pairs=tuple((spec,fetch_pinned_text(spec,allow_network=True)) for spec in specs)
    return describe_pinned_session(pairs,session_date=session_date)
