"""Private F&O pair audit against explicit operator-supplied contract metadata."""
from __future__ import annotations

from bisect import bisect_right
import csv
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import io
import json
import re

from nexus_titan.data.fo_vendor_row_screen import (
    MAX_BYTES, inspect_vendor_rows, _day, _price, SYMBOL,
)
from nexus_titan.data.fo_vendor_sample_screen import VendorSampleBlocked

MAX_CONTRACTS = 512
MAX_MASTER_BYTES = 262144
BASE_KEYS = {"symbol", "role", "underlying", "expiry_date", "lot_size",
             "tick_size", "effective_from", "effective_to"}


def _unique(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise VendorSampleBlocked("Duplicate JSON key")
        out[k] = v
    return out


def _parse_master(raw, session, underlying):
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_MASTER_BYTES:
        raise VendorSampleBlocked("Contract master byte limit")
    try:
        root = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as exc:
        raise VendorSampleBlocked("Invalid contract master JSON") from exc
    if (type(root) is not dict or set(root) != {"schema", "source_reference", "contracts"}
            or root["schema"] != "titan.fo.sample-contract-master.v1"
            or type(root["source_reference"]) is not str
            or not 1 <= len(root["source_reference"].strip()) <= 512
            or type(root["contracts"]) is not list
            or not 1 <= len(root["contracts"]) <= MAX_CONTRACTS):
        raise VendorSampleBlocked("Invalid contract master declaration")
    contracts = {}
    identities = set()
    for c in root["contracts"]:
        if type(c) is not dict or c.get("role") not in ("futures", "options"):
            raise VendorSampleBlocked("Invalid contract role")
        extra = {"strike", "option_type"} if c["role"] == "options" else set()
        if (set(c) != BASE_KEYS | extra or type(c["symbol"]) is not str
                or not SYMBOL.fullmatch(c["symbol"]) or c["symbol"] in contracts
                or c["underlying"] != underlying
                or type(c["lot_size"]) is not int or not 1 <= c["lot_size"] <= 10**12
                or any(type(c[k]) is not str for k in
                       ("expiry_date", "effective_from", "effective_to", "tick_size"))):
            raise VendorSampleBlocked("Invalid contract identity")
        start, end, expiry = (_day(c[k]) for k in ("effective_from","effective_to","expiry_date"))
        if not start <= session <= end or session > expiry:
            raise VendorSampleBlocked("Contract outside declared validity")
        tick = _price(c["tick_size"])
        identity = (c["role"], expiry)
        if extra:
            if type(c["strike"]) is not str or c["option_type"] not in ("CE","PE"):
                raise VendorSampleBlocked("Invalid option master identity")
            identity += (_price(c["strike"]), c["option_type"])
        if identity in identities:
            raise VendorSampleBlocked("Ambiguous contract master identity")
        identities.add(identity)
        contracts[c["symbol"]] = (c, expiry, tick)
    return contracts


def _checked_rows(raw, role, mapping, master):
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True):
        v = {k: row[col] for k, col in mapping.items()}
        symbol = v["symbol"]
        if symbol not in master:
            raise VendorSampleBlocked("Market row missing from declared master")
        c, expiry, tick = master[symbol]
        if (c["role"] != role or _day(v["expiry_date"]) != expiry
                or int(v["lot_size"]) != c["lot_size"]):
            raise VendorSampleBlocked("Market row contract mismatch")
        if role == "options":
            if (v["underlying"] != c["underlying"]
                    or Decimal(v["strike"]) != Decimal(c["strike"])
                    or v["option_type"] != c["option_type"]):
                raise VendorSampleBlocked("Option identity mismatch")
            prices = ("bid","ask","ltp")
        else:
            prices = ("open","high","low","close")
        if any(Decimal(v[k]) % tick != 0 for k in prices):
            raise VendorSampleBlocked("Price off declared tick grid")
        yield datetime.fromisoformat(v["timestamp"]), symbol


def audit_fo_session_pair(futures, options, master_bytes, *, futures_mapping,
                          options_mapping, session_date, underlying,
                          max_completed_age_seconds=60):
    """Use immutable bytes; structural QA then causal alignment, no fills.

    A bar labelled t becomes usable at t+60 seconds under the declared
    minute-open profile. Missing or stale prior bars block the pair.
    Source authenticity and timestamp semantics remain unverified.
    """
    if (type(session_date) is not date or underlying not in ("NIFTY","BANKNIFTY")
            or type(max_completed_age_seconds) is not int
            or not 0 <= max_completed_age_seconds <= 300
            or any(type(x) is not bytes or not 1 <= len(x) <= MAX_BYTES
                   for x in (futures, options))):
        raise VendorSampleBlocked("Invalid pair input or age budget")
    master = _parse_master(master_bytes, session_date, underlying)
    f = inspect_vendor_rows(io.BytesIO(futures), role="futures",
                            mapping=futures_mapping, session_date=session_date)
    o = inspect_vendor_rows(io.BytesIO(options), role="options",
                            mapping=options_mapping, session_date=session_date)
    ends = [t+timedelta(minutes=1)
            for t, _ in _checked_rows(futures, "futures", futures_mapping, master)]
    aligned = max_age_us = 0
    for t, _ in _checked_rows(options, "options", options_mapping, master):
        idx = bisect_right(ends, t)-1
        if idx < 0:
            raise VendorSampleBlocked("No completed futures bar for option observation")
        age = t-ends[idx]
        if age > timedelta(seconds=max_completed_age_seconds):
            raise VendorSampleBlocked("Completed futures bar is stale")
        max_age_us = max(max_age_us, age//timedelta(microseconds=1))
        aligned += 1
    return {
        "schema": "titan.fo.session-pair-audit.v1",
        "status": "DECLARED_METADATA_AND_CAUSAL_SHAPE_ONLY",
        "underlying": underlying, "session_date": session_date.isoformat(),
        "futures": f, "options": o, "aligned_option_rows": aligned,
        "max_completed_bar_age_microseconds": max_age_us,
        "max_completed_age_seconds": max_completed_age_seconds,
        "contract_master_sha256": hashlib.sha256(master_bytes).hexdigest(),
        "declared_metadata_consistent": True,
        "official_contract_metadata_verified": False,
        "timestamp_semantics_verified": False,
        "license_verified": False, "actual_market_data_verified": False,
        "real_replay_verified": False, "eligible_for_stage59": False,
        "paper_order_authorized": False, "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }


def discover_replay_windows(futures,options,master_bytes,*,futures_mapping,
                            options_mapping,session_date,underlying,limit=100):
    """Inventory exact minute CE/PE pairs; never rank strategies or select a trade.

    Only declared structurally consistent data is considered. Depth flags
    are indicative of one displayed lot, not authenticated executable size.
    """
    if type(limit) is not int or not 1<=limit<=500:
        raise VendorSampleBlocked("Window output limit must be 1 through 500")
    audit=audit_fo_session_pair(futures,options,master_bytes,
        futures_mapping=futures_mapping,options_mapping=options_mapping,
        session_date=session_date,underlying=underlying)
    master=_parse_master(master_bytes,session_date,underlying)
    future_symbols={s for _,s in _checked_rows(futures,"futures",futures_mapping,master)}
    quotes={}
    nonminute=0
    for row in csv.DictReader(io.StringIO(options.decode("utf-8-sig")),strict=True):
        v={k:row[col] for k,col in options_mapping.items()}
        t=datetime.fromisoformat(v["timestamp"])
        if t.second or t.microsecond:
            nonminute+=1
            continue
        c,expiry,tick=master[v["symbol"]]
        key=(expiry,Decimal(c["strike"]),c["lot_size"],c["effective_from"],c["effective_to"],tick)
        by_time=quotes.setdefault(key,{})
        by_time.setdefault(t,{})[c["option_type"]]=(
            v["symbol"],int(v["bid_quantity"]),int(v["ask_quantity"]))
    rows=[]
    full=usable=depth_limited=0
    incomplete=0
    for key,by_time in sorted(quotes.items()):
        expiry,strike,lot,_,_,_=key
        for t,first in sorted(by_time.items()):
            if set(first)!={"CE","PE"}:
                incomplete+=1
                continue
            end=t+timedelta(minutes=1)
            second=by_time.get(end,{})
            if set(second)!={"CE","PE"} or any(first[k][0]!=second[k][0] for k in ("CE","PE")):
                continue
            full+=1
            sufficient={k:first[k][2]>=lot and second[k][1]>=lot for k in ("CE","PE")}
            usable+=sum(sufficient.values())
            depth_limited+=2-sum(sufficient.values())
            if len(rows)<limit:
                rows.append({"expiry_date":expiry.isoformat(),"strike":str(strike),
                    "lot_size":lot,"entry_at":t.isoformat(),"exit_at":end.isoformat(),
                    "ce_symbol":first["CE"][0],"pe_symbol":first["PE"][0],
                    "ce_one_lot_displayed_depth":sufficient["CE"],
                    "pe_one_lot_displayed_depth":sufficient["PE"]})
    contiguous=audit["futures"]["within_window_missing_minutes"]==0
    return {"schema":"titan.fo.replay-window-inventory.v1",
        "status":"DECLARED_WINDOW_INVENTORY_ONLY",
        "underlying":underlying,"session_date":session_date.isoformat(),
        "source_audit":audit,"future_symbol":next(iter(future_symbols)),
        "futures_window_contiguous":contiguous,
        "nonminute_option_rows_excluded":nonminute,
        "incomplete_pair_timestamps":incomplete,
        "matching_two_minute_pair_windows":full,
        "directional_cases_with_one_lot_displayed_depth":usable,
        "directional_cases_with_insufficient_displayed_depth":depth_limited,
        "windows":rows,"windows_returned":len(rows),"windows_omitted":full-len(rows),
        "ordering":"CONTRACT_IDENTITY_THEN_TIME_NOT_PERFORMANCE",
        "preparation_prerequisites_complete":False,
        "actual_market_data_verified":False,"license_verified":False,
        "strategy_performance_verified":False,"paper_order_authorized":False,
        "live_trading_authorized":False,"broker_orders_transmitted":0}
