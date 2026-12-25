"""Bounded, research-only Dhan capability survey; no trading endpoints."""
from datetime import date, datetime, timedelta, time
from decimal import Decimal as D
from http.client import HTTPSConnection
import json
import re
from time import monotonic, sleep

from nexus_titan.data.dhan_readonly import _expiry, _read, check, resolve
from nexus_titan.data.kite_readonly import IST, _aware, _pairs

INDEX = {"NIFTY": 13, "BANKNIFTY": 25}
PATHS = {"expiry": "/v2/optionchain/expirylist", "chain": "/v2/optionchain",
         "intraday": "/v2/charts/intraday", "rolling": "/v2/charts/rollingoption"}
OHLC = ("open", "high", "low", "close")
ROLLING = OHLC + ("volume", "iv", "oi", "spot", "strike")


class Denied(Exception):
    def __init__(self, reason, code=None):
        super().__init__(reason)
        self.code = code


# Only locally defined labels may be emitted; never return arbitrary API text.
LABELS = frozenset(("SCHEMA", "CHAIN_STATUS", "CHAIN_DATA", "CHAIN_SPOT",
                    "CHAIN_SIZE", "CHAIN_STRIKE", "CHAIN_LEG", "CHAIN_DUPLICATE_ID",
                    "ATM_MASTER", "CHART_STATUS", "CHART_DATA", "CHART_FIELDS",
                    "CHART_EMPTY", "CHART_LENGTH", "CHART_TIMESTAMP",
                    "CHART_WINDOW", "CHART_ORDER", "CHART_PRICE",
                    "CHART_VOLUME", "CHART_ROLLING", "HTTP_ERROR",
                    "RESPONSE_SIZE", "RESPONSE_JSON", "AUTH_WINDOW",
                    "ARCHIVE_FAILED", "TIMESTAMP_TYPE", "TIMESTAMP_RANGE",
                    "TIMESTAMP_FRACTIONAL", "TIMESTAMP_ALIGNMENT", "LEG_ID",
                    "LEG_BID", "LEG_ASK", "LEG_LAST", "LEG_OI", "LEG_VOLUME",
                    "LEG_IV", "LEG_GREEKS", "LEG_DELTA", "LEG_GAMMA",
                    "LEG_THETA", "LEG_VEGA", "LEG_PREVIOUS_OI"))


def reason(exc):
    if isinstance(exc, Denied):
        label = str(exc)
        if label in LABELS or re.fullmatch(r"HTTP_[1-5][0-9]{2}", label):
            return label
    if isinstance(exc, (TimeoutError, OSError)):
        return "TRANSPORT"
    return "SCHEMA_OR_TRANSPORT"


def guarded(label, fn):
    try:
        return fn()
    except Exception:
        raise Denied(label) from None


def require(condition, label="SCHEMA"):
    if not condition:
        raise Denied(label)


def number(value, low=0, high=10**12):
    require(type(value) in (int, float, D))
    v = D(str(value))
    require(v.is_finite() and low <= v <= high)
    return v


def integer(value, low=0, high=10**15):
    # JSON decimals such as 1875.0 are exact counts, never round or truncate.
    require(type(value) in (int,D))
    if type(value) is D:
        require(value.is_finite() and low <= value <= high and value == value.to_integral_value())
    require(low <= value <= high)
    return int(value)


def epoch_seconds(value):
    require(type(value) in (int,D), "TIMESTAMP_TYPE")
    if type(value) is D:
        require(value.is_finite(), "TIMESTAMP_RANGE")
    require(1 <= value <= 4102444800, "TIMESTAMP_RANGE")
    if type(value) is D:
        require(value == value.to_integral_value(), "TIMESTAMP_FRACTIONAL")
    return int(value)


def expiry_list(payload, day):
    require(payload["status"] == "success")
    values = payload["data"]
    require(type(values) is list and 0 < len(values) <= 100)
    require(all(type(v) is str and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) for v in values))
    dates = [date.fromisoformat(v) for v in values]
    require(len(set(dates)) == len(dates))
    future = sorted(d for d in dates if d >= day)
    require(bool(future))
    return future


def leg(row):
    require(type(row) is dict, "CHAIN_LEG")
    def field(label,key,parser):
        return guarded(label,lambda:parser(row[key]))
    ident = field("LEG_ID","security_id",lambda v:integer(v,1,2**32-1))
    bid = field("LEG_BID","top_bid_price",number)
    ask = field("LEG_ASK","top_ask_price",number)
    liquid = 0 < bid < ask
    greeks = row.get("greeks")
    require(type(greeks) is dict,"LEG_GREEKS")
    def greek(label,key,lo,hi=10**12):
        return guarded(label,lambda:number(greeks[key],lo,hi))
    return dict(id=ident, last=field("LEG_LAST","last_price",number),
                oi=field("LEG_OI","oi",integer),volume=field("LEG_VOLUME","volume",integer),
                iv=field("LEG_IV","implied_volatility",number),
                bid=bid, ask=ask, liquid=liquid,
                delta=greek("LEG_DELTA","delta",-1,1),
                gamma=greek("LEG_GAMMA","gamma",0),
                theta=greek("LEG_THETA","theta",-10**12),
                vega=greek("LEG_VEGA","vega",0),
                previous_oi=field("LEG_PREVIOUS_OI","previous_oi",integer) if "previous_oi" in row else None)


def chain_summary(payload, master, symbol, expiry, received):
    require(type(payload) is dict and payload.get("status", "success") == "success", "CHAIN_STATUS")
    data = payload.get("data")
    require(type(data) is dict, "CHAIN_DATA")
    spot = guarded("CHAIN_SPOT", lambda: number(data["last_price"], 1, 10**6))
    raw = data.get("oc")
    require(type(raw) is dict and 1 <= len(raw) <= 2000, "CHAIN_SIZE")
    rows, ids = {}, set()
    for key, value in raw.items():
        require(type(key) is str and re.fullmatch(r"\d{1,7}(?:\.\d{1,8})?", key), "CHAIN_STRIKE")
        strike = D(key)
        require(0 < strike <= 10**6 and strike not in rows, "CHAIN_STRIKE")
        require(type(value) is dict and "ce" in value and "pe" in value,"CHAIN_LEG")
        ce, pe = leg(value["ce"]), leg(value["pe"])
        require(ce["id"] != pe["id"] and not ids.intersection((ce["id"], pe["id"])), "CHAIN_DUPLICATE_ID")
        ids.update((ce["id"], pe["id"]))
        rows[strike] = (ce, pe)
    atm = min(rows, key=lambda k: (abs(k-spot), k))
    pair = guarded("ATM_MASTER", lambda: resolve(master, received.date(), symbol, expiry, atm))
    ce, pe = rows[atm]
    require(pair.ids == (ce["id"], pe["id"]), "ATM_MASTER")
    call_oi, put_oi = (sum(row[i]["oi"] for row in rows.values()) for i in (0, 1))
    def compact(x):
        return {k: str(v) if isinstance(v, D) else v for k, v in x.items() if k != "id"}
    return dict(symbol=symbol, expiry=expiry.isoformat(), received_at=received.isoformat(),
                freshness="UNVERIFIED_SNAPSHOT", strikes=len(rows), spot=str(spot),
                atm=str(atm), atm_lot=pair.lot, master_digest=pair.master_digest,
                atm_ce=compact(ce), atm_pe=compact(pe),
                call_oi=call_oi, put_oi=put_oi,
                pcr=str((D(put_oi)/call_oi).quantize(D("0.0001"))) if call_oi else None,
                liquid_pairs=sum(a["liquid"] and b["liquid"] for a,b in rows.values()))


def chart_data(payload, *, rolling=False, side="ce"):
    require(type(payload) is dict and payload.get("status","success") == "success", "CHART_STATUS")
    if rolling:
        require(side in ("ce","pe"), "CHART_DATA")
        payload = guarded("CHART_DATA", lambda: payload["data"][side])
    require(type(payload) is dict, "CHART_DATA")
    return payload


def candles(payload, start, end, *, interval, rolling=False, side="ce"):
    payload = chart_data(payload, rolling=rolling, side=side)
    fields = (ROLLING if rolling else OHLC) + ("timestamp",)
    require(all(type(payload.get(k)) is list for k in fields), "CHART_FIELDS")
    n = len(payload["timestamp"])
    require(0 < n <= 12000, "CHART_EMPTY")
    require(all(len(payload[k]) == n for k in fields), "CHART_LENGTH")
    vol = payload.get("volume")
    # Spot indices have no intrinsic trade volume. Missing volume is not zero.
    if not rolling and (vol is None or vol == []):
        volume_status = "NOT_PROVIDED"
        vol = None
    else:
        require(type(vol) is list and len(vol) == n, "CHART_VOLUME")
        volume_status = "PROVIDER_VALUE_UNVERIFIED"
    previous = None
    days = set()
    per_day = {}
    strike_changes = 0
    last_strike = None
    gaps = 0
    for i in range(n):
        stamp = epoch_seconds(payload["timestamp"][i])
        dt = datetime.fromtimestamp(stamp, IST)
        require(start <= dt < end and time(9,15) <= dt.time() < time(15,30), "CHART_WINDOW")
        require(dt.second == 0 and dt.microsecond == 0 and (dt.hour*60+dt.minute-555)%interval == 0, "TIMESTAMP_ALIGNMENT")
        require(previous is None or stamp > previous, "CHART_ORDER")
        if previous is not None and datetime.fromtimestamp(previous,IST).date() == dt.date():
            gaps += max(0,(stamp-previous)//(60*interval)-1)
        previous = stamp
        days.add(dt.date())
        per_day[dt.date()] = per_day.get(dt.date(),0)+1
        o,h,l,c = guarded("CHART_PRICE", lambda: tuple(number(payload[k][i], 0 if rolling else D("0.000001")) for k in OHLC))
        require(l <= min(o,c) <= max(o,c) <= h, "CHART_PRICE")
        if vol is not None:
            guarded("CHART_VOLUME",lambda: number(vol[i],0))
        if rolling:
            for k in ("iv","oi","spot","strike"):
                guarded("CHART_ROLLING",lambda: number(payload[k][i],1 if k in ("spot","strike") else 0))
            strike = number(payload["strike"][i],1)
            strike_changes += last_strike is not None and strike != last_strike
            last_strike = strike
    return dict(rows=n, days=len(days), interval=interval, volume_status=volume_status, interior_missing=gaps,
                full_375_minute_days=sum(v==375 for v in per_day.values()) if interval==1 else None,
                first=datetime.fromtimestamp(epoch_seconds(payload["timestamp"][0]),IST).isoformat(),
                last=datetime.fromtimestamp(previous,IST).isoformat(),
                rolling_strike_changes=strike_changes if rolling else None,
                use="RESEARCH_ONLY_ROLLING_NOT_FIXED_CONTRACT" if rolling else "HISTORICAL_ONLY")


def shape(payload, route, side):
    # Fixed field names and array lengths only; no raw values or unknown keys.
    if not isinstance(payload,dict):
        return {"object":False}
    if route == "chain":
        data=payload.get("data")
        oc=data.get("oc") if isinstance(data,dict) else None
        if not isinstance(oc,dict):
            return {"chain_object":False}
        return {"strikes":len(oc),"paired_objects":sum(isinstance(v,dict) and
                isinstance(v.get("ce"),dict) and isinstance(v.get("pe"),dict) for v in oc.values())}
    if route == "rolling":
        data=payload.get("data")
        payload=data.get(side) if isinstance(data,dict) else None
    if not isinstance(payload,dict):
        return {"object":False}
    result={k:len(payload[k]) if isinstance(payload.get(k),list) else
            "ABSENT_OR_NOT_ARRAY" for k in ROLLING+("timestamp",)}
    stamps=payload.get("timestamp")
    if type(stamps) is list and len(stamps)<=12000:
        counts={}
        for value in stamps:
            try:
                v=epoch_seconds(value)
                label=("INTEGRAL_DECIMAL" if type(value) is D else "INTEGER") if v%60==0 else "OFF_MINUTE"
            except Denied as exc:
                label=reason(exc)
            counts[label]=counts.get(label,0)+1
        result["timestamp_kinds"]=counts
    return result


def checked(payload, route, fn, side="ce"):
    try:
        return fn()
    except Denied as e:
        e.shape = shape(payload,route,side)
        raise
    except Exception:
        e = Denied("SCHEMA")
        e.shape = shape(payload,route,side)
        raise e from None


def _post(route, client, token, body):
    require(route in PATHS)
    conn = HTTPSConnection("api.dhan.co", timeout=12)
    try:
        conn.request("POST", PATHS[route], json.dumps(body), {
            "access-token":token, "client-id":client, "Content-Type":"application/json",
            "Accept":"application/json"})
        r = conn.getresponse()
        if r.status != 200:
            code = None
            hints = []
            try:
                error=json.loads(r.read(16385), object_pairs_hook=_pairs)
                candidate=error.get("errorCode")
                if isinstance(candidate,str) and re.fullmatch(r"DH-[0-9]{3}",candidate):
                    code=candidate
                # Report only names from a finite field allowlist, never provider text.
                msg=error.get("errorMessage")
                if isinstance(msg,str) and len(msg)<=4096:
                    fields=("securityId","exchangeSegment","instrument","expiryFlag","expiryCode",
                            "strike","drvOptionType","requiredData","fromDate","toDate","interval")
                    hints=[f for f in fields if re.search(r"(?<![A-Za-z0-9_])"+f+r"(?![A-Za-z0-9_])",msg,re.I)]
            except Exception:
                pass
            exc=Denied("HTTP_"+str(r.status) if type(r.status) is int and 100 <= r.status <= 599 else "HTTP_ERROR",code)
            if hints:
                exc.hints=hints
            raise exc
        raw = r.read(8_000_001)
        require(0 < len(raw) <= 8_000_000, "RESPONSE_SIZE")
        return guarded("RESPONSE_JSON",lambda: json.loads(raw, object_pairs_hook=_pairs, parse_float=D))
    finally:
        conn.close()


def survey(client, token, *, authorized=False, clock=lambda:datetime.now(IST), pause=sleep, archive=None):
    """At most ten data POST calls. Return summaries only, no upstream text."""
    require(authorized is True)
    require(type(client) is str and re.fullmatch(r"[0-9]{1,24}",client))
    require(type(token) is str and re.fullmatch(r"[A-Za-z0-9._~-]{1,4096}",token))
    now = _aware(clock())
    try:
        until = _expiry(_read("profile",client,token), client, now)
        master = _read("master")
    except Exception:
        raise Denied("PROFILE_OR_MASTER") from None
    output = dict(provider="DHAN", research_only=True, broker_orders=0,
                  session_unchanged=True, results={})
    last = None
    count = 0
    stop = False
    def post(route, body):
        nonlocal last,count,stop
        require(not stop and count < 10)
        if last is not None:
            pause(max(0, 3.2-(monotonic()-last)))
        current = _aware(clock())
        require(now <= current < until and current.date() == now.date(),"AUTH_WINDOW")
        count += 1
        last = monotonic()
        try:
            return _post(route,client,token,body)
        except Denied as e:
            if str(e) in ("HTTP_401","HTTP_403","HTTP_429"):
                stop = True
            raise
    def attempt(label, fn):
        if stop:
            output["results"][label] = {"status":"SKIPPED_AUTH_OR_LIMIT"}
            return None
        try:
            value = fn()
            output["results"][label] = {"status":"PASS_SCHEMA", **value}
            return value
        except Exception as exc:
            entry = {"status":"UNVERIFIED", "reason":reason(exc)}
            if isinstance(exc,Denied) and isinstance(exc.code,str) and re.fullmatch(r"DH-[0-9]{3}",exc.code):
                entry["provider_code"]=exc.code
            if isinstance(exc,Denied) and hasattr(exc,"hints"):
                entry["field_hints"]=exc.hints
            if isinstance(exc,Denied) and hasattr(exc,"shape"):
                entry["shape"]=exc.shape
            output["results"][label] = entry
            return None
    end_day = now.date()
    start_day = end_day-timedelta(days=7)
    start = datetime.combine(start_day,time(),IST)
    end = datetime.combine(end_day,time(),IST)
    for symbol, ident in INDEX.items():
        base = dict(UnderlyingScrip=ident,UnderlyingSeg="IDX_I")
        result = attempt(symbol+"_EXPIRY", lambda: dict(expiries=[d.isoformat() for d in expiry_list(post("expiry",base),now.date())]))
        if result:
            expiry = date.fromisoformat(result["expiries"][0])
            def chain_check():
                p=post("chain",dict(base,Expiry=expiry.isoformat()))
                return checked(p,"chain",lambda:chain_summary(p,master,symbol,expiry,_aware(clock())))
            attempt(symbol+"_CHAIN",chain_check)
        else:
            output["results"][symbol+"_CHAIN"]={"status":"SKIPPED_EXPIRY"}
        body = dict(securityId=str(ident),exchangeSegment="IDX_I",instrument="INDEX",interval=1,oi=False,
                    fromDate=start.strftime("%Y-%m-%d %H:%M:%S"),toDate=end.strftime("%Y-%m-%d %H:%M:%S"))
        def history_check():
            p=post("intraday",body)
            result=checked(p,"intraday",lambda:candles(p,start,end,interval=1))
            if archive is not None:
                result.update(guarded("ARCHIVE_FAILED",lambda:archive(symbol,p,start,end)))
            return result
        attempt(symbol+"_INTRADAY",history_check)
        # A small old date window; no assumption that rolling data represent a fixed contract.
        oldstart = start-timedelta(days=35)
        oldend = end-timedelta(days=35)
        for option, side in (("CALL","ce"),("PUT","pe")):
            body = dict(exchangeSegment="NSE_FNO",instrument="OPTIDX",securityId=str(ident),
                        interval=1,expiryFlag="MONTH",expiryCode=1,strike="ATM",
                        drvOptionType=option,requiredData=list(ROLLING),
                        fromDate=oldstart.date().isoformat(),toDate=oldend.date().isoformat())
            def rolling_check():
                p=post("rolling",body)
                return checked(p,"rolling",lambda:candles(p,oldstart,oldend,interval=1,rolling=True,side=side),side)
            attempt(symbol+"_ROLLING_"+option,rolling_check)
    output["requests"]=count
    return output
