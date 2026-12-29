"""One-shot Dhan v2 NSE index option diagnostics. No account mutations."""
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal as D
from hashlib import sha256
from http.client import HTTPSConnection
import io
import json
from math import isfinite
import re
from struct import unpack_from
from urllib.parse import urlencode

from nexus_titan.data.kite_readonly import IST, MarketDataDenied, _aware, _pairs


def check(ok):
    if not ok:
        raise MarketDataDenied("Dhan data validation failed")


@dataclass(frozen=True)
class Pair:
    symbol: str
    expiry: date
    strike: D
    ids: tuple
    lot: int
    master_digest: str
    day: date


def resolve(raw, day, symbol, expiry, strike):
    """Resolve an exact CE/PE pair from the compact master, never guess an expiry."""
    check(type(raw) is bytes and 0 < len(raw) <= 100_000_000 and type(day) is date
          and type(expiry) is date and day <= expiry and symbol in ("NIFTY","BANKNIFTY")
          and type(strike) is D and strike.is_finite() and strike > 0)
    fields = ("SEM_EXM_EXCH_ID","SEM_SEGMENT","SEM_INSTRUMENT_NAME","SEM_SMST_SECURITY_ID",
              "SEM_CUSTOM_SYMBOL","SEM_EXPIRY_DATE","SEM_STRIKE_PRICE","SEM_LOT_UNITS","SEM_OPTION_TYPE")
    table = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    check(table.fieldnames and all(table.fieldnames.count(k) == 1 for k in fields))
    found = {}
    for row in table:
        if (row["SEM_EXM_EXCH_ID"], row["SEM_SEGMENT"], row["SEM_INSTRUMENT_NAME"]) != ("NSE","D","OPTIDX"):
            continue
        if row["SEM_CUSTOM_SYMBOL"].split()[:1] != [symbol]:
            continue
        if date.fromisoformat(row["SEM_EXPIRY_DATE"].split()[0]) != expiry or D(row["SEM_STRIKE_PRICE"]) != strike:
            continue
        kind = row["SEM_OPTION_TYPE"]
        token, lot = int(row["SEM_SMST_SECURITY_ID"]), D(row["SEM_LOT_UNITS"])
        check(kind in ("CE","PE") and kind not in found and 0 < token < 2**32
              and 0 < lot <= 100000 and lot == int(lot))
        found[kind] = token, int(lot)
    check(set(found) == {"CE","PE"})
    (ce, size), (pe, other) = found["CE"], found["PE"]
    check(size == other and ce != pe)
    return Pair(symbol, expiry, strike, (ce,pe), size, sha256(raw).hexdigest(), day)


def _price(value):
    check(type(value) in (int,float,D) and isfinite(value) and 0 < value <= 1000000)
    cents = value * 100
    check(abs(cents-round(cents)) < 0.2)
    return round(cents)


@dataclass(frozen=True)
class Depth:
    token: int
    traded: datetime
    last: int
    bid: int
    ask: int
    buy_qty: int
    sell_qty: int
    volume: int


def _depth(pair, now, token, stamp, last, bid, ask, bq, aq, volume):
    now = _aware(now)
    check(token in pair.ids and now.date() == stamp.date() == pair.day
          and time(9,15) <= stamp.time() <= now.time() < time(15,30)
          and timedelta(0) <= now-stamp <= timedelta(seconds=5)
          and all(type(n) is int and pair.lot <= n < 2**32 for n in (bq,aq,volume)))
    result = Depth(token, stamp, _price(last), _price(bid), _price(ask), bq, aq, volume)
    check(0 < result.bid < result.ask and result.last > 0)
    return result


class StreamDenied(MarketDataDenied):
    """Labels are internal constants, never server text."""


def full(packet, pair, received):
    """Full mode uses last trade time, not a separate quote timestamp."""
    if type(packet) is not bytes:
        raise StreamDenied("NON_BINARY")
    if len(packet) < 8:
        raise StreamDenied("SHORT_HEADER")
    code, length, segment, token = unpack_from("<BHBI", packet)
    if code == 50 and len(packet) == length == 10:
        reason = unpack_from("<H", packet, 8)[0]
        raise StreamDenied("DISCONNECT_" + str(reason) if 805 <= reason <= 809 else "DISCONNECT")
    if length != len(packet):
        raise StreamDenied("LENGTH_MISMATCH")
    if segment != 2:
        raise StreamDenied("SEGMENT")
    if token not in pair.ids:
        raise StreamDenied("CONTRACT")
    # Open interest and previous close carry no fresh trade or executable depth.
    if (code, length) in ((5, 12), (6, 16)):
        return None
    if code != 8 or length != 162:
        raise StreamDenied("UNEXPECTED_PACKET")
    last, _, epoch, _, volume = unpack_from("<fHIfI", packet, 8)
    bq, aq, _, _, bid, ask = unpack_from("<IIHHff", packet, 62)
    stamp = datetime.fromtimestamp(epoch, IST)
    received = _aware(received)
    if stamp.date() != pair.day:
        raise StreamDenied("TRADE_DATE")
    if stamp > received:
        raise StreamDenied("FUTURE_TRADE")
    if received - stamp > timedelta(seconds=5):
        raise StreamDenied("STALE_TRADE")
    if min(bq, aq, volume) < pair.lot:
        raise StreamDenied("INSUFFICIENT_SIZE")
    if bid >= ask:
        raise StreamDenied("CROSSED_BOOK")
    try:
        return _depth(pair, received, token, stamp, last, bid, ask, bq, aq, volume)
    except MarketDataDenied:
        raise StreamDenied("PRICE_OR_SESSION") from None


class ProfileDenied(MarketDataDenied):
    """Fixed HTTP status only; never includes credentials or response body."""


class QuoteDenied(MarketDataDenied):
    """Only fixed internal labels may reach the terminal."""
    def public_label(self):
        label = self.args[0] if self.args else None
        if type(label) is str and (re.fullmatch(r"HTTP_[1-5][0-9]{2}", label) or label in {
            "QUOTE_SCHEMA", "API_STATUS", "SEGMENT", "CONTRACT_IDS", "TRADE_TIME_FORMAT",
            "TRADE_DATE", "FUTURE_TRADE", "STALE_TRADE", "EMPTY_BOOK", "SIZE_FORMAT",
            "INSUFFICIENT_SIZE", "PRICE_OR_SESSION", "HTTP_ERROR",
        }):
            return label
        return "QUOTE_RESPONSE"


def _require(valid, label):
    if not valid:
        raise QuoteDenied(label)


def rest(data, pair, received):
    try:
        return _snapshot(data, pair, received)
    except QuoteDenied:
        raise
    except (TypeError, KeyError, IndexError, AttributeError, ValueError, ArithmeticError):
        raise QuoteDenied("QUOTE_SCHEMA") from None


def quote_time(r, pair, received):
    try:
        value = r["last_trade_time"]
        if re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}", value):
            fmt = "%d/%m/%Y %H:%M:%S"
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value):
            fmt = "%Y-%m-%d %H:%M:%S"
        else:
            raise ValueError
        stamp = datetime.strptime(value, fmt).replace(tzinfo=IST)
    except (KeyError, TypeError, ValueError):
        raise QuoteDenied("TRADE_TIME_FORMAT") from None
    _require(stamp.date() == received.date() == pair.day, "TRADE_DATE")
    _require(stamp <= received, "FUTURE_TRADE")
    return stamp


def _snapshot(data, pair, received):
    _require(data["status"] == "success", "API_STATUS")
    _require(set(data["data"]) == {"NSE_FNO"}, "SEGMENT")
    rows = data["data"]["NSE_FNO"]
    _require(set(rows) == set(map(str,pair.ids)), "CONTRACT_IDS")
    result = {}
    for token in pair.ids:
        r = rows[str(token)]
        stamp = quote_time(r, pair, received)
        _require(received - stamp <= timedelta(seconds=5), "STALE_TRADE")
        depth = r["depth"]
        _require(depth.get("buy") and depth.get("sell"), "EMPTY_BOOK")
        buy, sell = depth["buy"][0], depth["sell"][0]
        for value in (buy["quantity"], sell["quantity"], r["volume"]):
            _require(type(value) is int, "SIZE_FORMAT")
            _require(pair.lot <= value < 2**32, "INSUFFICIENT_SIZE")
        try:
            result[token] = _depth(pair, received, token, stamp, r["last_price"], buy["price"],
                                   sell["price"], buy["quantity"], sell["quantity"], r["volume"])
        except MarketDataDenied:
            raise QuoteDenied("PRICE_OR_SESSION") from None
    return result


def _read(route, client=None, token=None, ids=()):
    if route == "master":
        host, method, path = "images.dhan.co","GET","/api-data/api-scrip-master.csv"
        headers, body, limit = {}, None, 100_000_000
    else:
        check(route in ("profile","quote"))
        host, limit = "api.dhan.co", 262144
        if route == "profile":
            method, path, body = "GET","/v2/profile",None
            headers = {"access-token":token,"dhanClientId":client}
        else:
            method, path = "POST","/v2/marketfeed/quote"
            body = json.dumps({"NSE_FNO":ids})
            headers = {"access-token":token,"client-id":client,"Content-Type":"application/json"}
    conn = HTTPSConnection(host,timeout=10)
    try:
        conn.request(method,path,body=body,headers=headers)
        response = conn.getresponse()
        if route == "quote" and response.status != 200:
            code = response.status
            label = "HTTP_" + str(code) if type(code) is int and 100 <= code <= 599 else "HTTP_ERROR"
            raise QuoteDenied(label)
        if route == "profile" and response.status != 200:
            code = response.status
            raise ProfileDenied(code if type(code) is int and 100 <= code <= 599 else 0)
        check(response.status == 200)
        raw = response.read(limit+1)
        check(0 < len(raw) <= limit)
        return raw if route == "master" else json.loads(raw,object_pairs_hook=_pairs,parse_float=D)
    finally:
        conn.close()


CONNECT_TIMEOUT = 15
RECEIVE_TIMEOUT = 5
CLOSE_TIMEOUT = 2


def _socket(client, token):
    import websocket
    trace = getattr(websocket, "isEnabledForTrace", None)
    if trace is None:
        from websocket._logging import isEnabledForTrace as trace
    check(trace() is False)
    query = urlencode(dict(version=2, token=token, clientId=client, authType=2))
    try:
        ws = websocket.create_connection("wss://api-feed.dhan.co/?"+query, timeout=CONNECT_TIMEOUT,
                                         redirect_limit=0, suppress_origin=True)
    except websocket.WebSocketBadStatusException as exc:
        code = exc.status_code
        if type(code) is int and 100 <= code <= 599:
            raise StreamDenied("HANDSHAKE_" + str(code)) from None
        raise StreamDenied("HANDSHAKE") from None
    except websocket.WebSocketTimeoutException:
        raise TimeoutError() from None
    try:
        check(ws.getstatus() == 101)
        # Upgrade allowance must not extend market-data receive freshness.
        ws.settimeout(RECEIVE_TIMEOUT)
    except Exception:
        ws.shutdown()
        raise MarketDataDenied("Dhan upgrade or receive timeout setup failed") from None
    return _BoundedReader(ws, websocket)


class StreamTransport(ConnectionResetError):
    """Fixed, credential-free classification of a websocket operation failure."""
    LABELS = frozenset(("SOCKET_TIMEOUT", "SOCKET_CLOSED", "SOCKET_RESET"))

    def __init__(self, label):
        check(label in self.LABELS)
        self.label = label
        super().__init__(label)


class _BoundedReader:
    def __init__(self, ws, module):
        self.ws = ws
        self.timeout_error = module.WebSocketTimeoutException
        self.closed_error = module.WebSocketConnectionClosedException

    def _call(self, operation, *args):
        try:
            return operation(*args)
        except (self.timeout_error, TimeoutError):
            raise StreamTransport("SOCKET_TIMEOUT") from None
        except self.closed_error:
            raise StreamTransport("SOCKET_CLOSED") from None
        except ConnectionError:
            raise StreamTransport("SOCKET_RESET") from None

    def recv(self):
        value = self._call(self.ws.recv)
        if value == "":
            raise StreamTransport("SOCKET_CLOSED")
        return value

    def send(self, message):
        return self._call(self.ws.send, message)

    def close(self):
        try:
            self.ws.close(timeout=CLOSE_TIMEOUT)
        finally:
            self.ws.shutdown()


def _expiry(profile, client, now):
    check(str(profile["dhanClientId"]) == client and profile["dataPlan"] == "Active")
    until = datetime.strptime(profile["tokenValidity"],"%d/%m/%Y %H:%M").replace(tzinfo=IST)
    plan = datetime.fromisoformat(profile["dataValidity"])
    if plan.tzinfo is None:
        plan = plan.replace(tzinfo=IST)
    check(now < min(until, plan))
    return min(until, plan)


def probe(client, token, symbol, expiry, strike, *, authorized=False, clock=lambda: datetime.now(IST)):
    """Dedicated owner-only check. Never forward raw data, credentials or upstream errors."""
    if authorized is not True:
        raise MarketDataDenied("Explicit read-only approval required")
    stage = "input"
    try:
        check(type(client) is str and re.fullmatch("[0-9]{1,24}",client)
              and type(token) is str and re.fullmatch("[A-Za-z0-9._~-]{1,4096}",token))
        start = _aware(clock())
        check(time(9,15) <= start.time() < time(15,30))
        stage = "profile"
        until = _expiry(_read("profile",client,token), client, _aware(clock()))
        stage = "instruments"
        pair = resolve(_read("master"),start.date(),symbol,expiry,strike)
        stage = "quotes"
        check(_aware(clock()) < until)
        baseline = rest(_read("quote",client,token,pair.ids), pair, _aware(clock()))
        stage = "stream"
        for attempt in range(2):
            check(_aware(clock()) < until)
            ws = _socket(client,token)
            try:
                ws.send(json.dumps(dict(RequestCode=21,InstrumentCount=2,InstrumentList=[
                    dict(ExchangeSegment="NSE_FNO", SecurityId=str(i)) for i in pair.ids])))
                latest = dict(baseline)
                seen = dict.fromkeys(pair.ids,0)
                for _ in range(60):
                    try:
                        packet = ws.recv()
                    except (ConnectionResetError, TimeoutError, BrokenPipeError):
                        if attempt:
                            raise
                        baseline = latest
                        break
                    now = _aware(clock())
                    check(start <= now < until and now-start <= timedelta(seconds=60))
                    tick = full(packet,pair,now)
                    if tick is None:
                        continue
                    old = latest[tick.token]
                    check(tick.traded >= old.traded and tick.volume >= old.volume)
                    if tick.traded > old.traded:
                        seen[tick.token] += 1
                    latest[tick.token] = tick
                    a,b = latest.values()
                    if (min(seen.values()) >= 2 and abs(a.traded-b.traded) <= timedelta(seconds=2)
                            and now-min(a.traded,b.traded) <= timedelta(seconds=5)):
                        return dict(provider="DHAN",status="PAIR_OBSERVED",symbol=symbol,
                                    as_of=now.isoformat(),min_updates=min(seen.values()),
                                    reconnects=attempt, paper_order_authorized=False,
                                    live_trading_authorized=False, broker_orders_transmitted=0)
                else:
                    raise MarketDataDenied("Pair incomplete")
            finally:
                ws.close()
        raise MarketDataDenied("Transport unavailable")
    except Exception:
        raise MarketDataDenied("Dhan check failed at "+stage) from None
