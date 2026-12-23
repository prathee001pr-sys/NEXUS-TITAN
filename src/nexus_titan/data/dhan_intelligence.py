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
    pass


def require(condition):
    if not condition:
        raise Denied("SCHEMA")


def number(value, low=0, high=10**12):
    require(type(value) in (int, float, D))
    v = D(str(value))
    require(v.is_finite() and low <= v <= high)
    return v


def integer(value, low=0, high=10**15):
    require(type(value) is int and low <= value <= high)
    return value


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
    ident = integer(row["security_id"], 1, 2**32-1)
    bid, ask = (number(row[k]) for k in ("top_bid_price", "top_ask_price"))
    # Illiquid strikes may legitimately have empty or crossed quotes.
    liquid = 0 < bid < ask
    greeks = row["greeks"]
    return dict(id=ident, last=number(row["last_price"]), oi=integer(row["oi"]),
                volume=integer(row["volume"]), iv=number(row["implied_volatility"]),
                bid=bid, ask=ask, liquid=liquid,
                delta=number(greeks["delta"], -1, 1),
                gamma=number(greeks["gamma"], 0),
                theta=number(greeks["theta"], -10**12),
                vega=number(greeks["vega"], 0),
                previous_oi=integer(row["previous_oi"]) if "previous_oi" in row else None)


def chain_summary(payload, master, symbol, expiry, received):
    require(payload.get("status", "success") == "success")
    data = payload["data"]
    spot = number(data["last_price"], 1, 10**6)
    raw = data["oc"]
    require(type(raw) is dict and 1 <= len(raw) <= 2000)
    rows, ids = {}, set()
    for key, value in raw.items():
        require(type(key) is str and re.fullmatch(r"\d{1,7}(?:\.\d{1,8})?", key))
        strike = D(key)
        require(0 < strike <= 10**6 and strike not in rows)
        ce, pe = leg(value["ce"]), leg(value["pe"])
        require(ce["id"] != pe["id"] and not ids.intersection((ce["id"], pe["id"])))
        ids.update((ce["id"], pe["id"]))
        rows[strike] = (ce, pe)
    atm = min(rows, key=lambda k: (abs(k-spot), k))
    pair = resolve(master, received.date(), symbol, expiry, atm)
    ce, pe = rows[atm]
    require(pair.ids == (ce["id"], pe["id"]))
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


def candles(payload, start, end, *, interval, rolling=False, side="ce"):
    require(payload.get("status", "success") == "success")
    if rolling:
        require(side in ("ce","pe"))
        payload = payload["data"][side]
    fields = (ROLLING if rolling else OHLC + ("volume",)) + ("timestamp",)
    require(type(payload) is dict and all(type(payload.get(k)) is list for k in fields))
    n = len(payload["timestamp"])
    require(0 < n <= 12000 and all(len(payload[k]) == n for k in fields))
    previous = None
    days = set()
    strike_changes = 0
    last_strike = None
    for i in range(n):
        stamp = integer(payload["timestamp"][i], 1)
        dt = datetime.fromtimestamp(stamp, IST)
        require(start <= dt < end and time(9,15) <= dt.time() < time(15,30))
        require(previous is None or stamp > previous)
        previous = stamp
        days.add(dt.date())
        o,h,l,c = (number(payload[k][i], 0) for k in OHLC)
        require(l <= min(o,c) <= max(o,c) <= h)
        number(payload["volume"][i], 0)
        if rolling:
            number(payload["iv"][i])
            number(payload["oi"][i])
            number(payload["spot"][i], 1)
            strike = number(payload["strike"][i], 1)
            strike_changes += last_strike is not None and strike != last_strike
            last_strike = strike
    return dict(rows=n, days=len(days), interval=interval,
                first=datetime.fromtimestamp(payload["timestamp"][0],IST).isoformat(),
                last=datetime.fromtimestamp(previous,IST).isoformat(),
                rolling_strike_changes=strike_changes if rolling else None,
                use="RESEARCH_ONLY_ROLLING_NOT_FIXED_CONTRACT" if rolling else "HISTORICAL_ONLY")


def _post(route, client, token, body):
    require(route in PATHS)
    conn = HTTPSConnection("api.dhan.co", timeout=12)
    try:
        conn.request("POST", PATHS[route], json.dumps(body), {
            "access-token":token, "client-id":client, "Content-Type":"application/json",
            "Accept":"application/json"})
        r = conn.getresponse()
        if r.status != 200:
            raise Denied("HTTP_"+str(r.status) if type(r.status) is int and 100 <= r.status <= 599 else "HTTP_ERROR")
        raw = r.read(8_000_001)
        require(0 < len(raw) <= 8_000_000)
        return json.loads(raw, object_pairs_hook=_pairs, parse_float=D)
    finally:
        conn.close()


def survey(client, token, *, authorized=False, clock=lambda:datetime.now(IST), pause=sleep):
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
        require(now <= current < until and current.date() == now.date())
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
            reason = str(exc) if isinstance(exc,Denied) and re.fullmatch(r"HTTP_[1-5][0-9]{2}",str(exc)) else "SCHEMA_OR_TRANSPORT"
            output["results"][label] = {"status":"UNVERIFIED", "reason":reason}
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
            attempt(symbol+"_CHAIN",lambda: chain_summary(post("chain",dict(base,Expiry=expiry.isoformat())),master,symbol,expiry,_aware(clock())))
        else:
            output["results"][symbol+"_CHAIN"]={"status":"SKIPPED_EXPIRY"}
        body = dict(securityId=str(ident),exchangeSegment="IDX_I",instrument="INDEX",interval="1",oi=False,
                    fromDate=start.strftime("%Y-%m-%d %H:%M:%S"),toDate=end.strftime("%Y-%m-%d %H:%M:%S"))
        attempt(symbol+"_INTRADAY",lambda: candles(post("intraday",body),start,end,interval=1))
        # A small old date window; no assumption that rolling data represent a fixed contract.
        oldstart = start-timedelta(days=35)
        oldend = end-timedelta(days=35)
        for option, side in (("CALL","ce"),("PUT","pe")):
            body = dict(exchangeSegment="NSE_FNO",instrument="OPTIDX",securityId=ident,
                        interval="1",expiryFlag="MONTH",expiryCode=1,strike="ATM",
                        drvOptionType=option,requiredData=list(ROLLING),
                        fromDate=oldstart.date().isoformat(),toDate=oldend.date().isoformat())
            attempt(symbol+"_ROLLING_"+option,lambda: candles(post("rolling",body),oldstart,oldend,interval=1,rolling=True,side=side))
    output["requests"]=count
    return output
