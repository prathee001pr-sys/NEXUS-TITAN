"""Bounded feed acceptance rehearsal. No execution or persistent credentials."""
import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import getpass
import io
import json
import re
import sys
from time import sleep
import warnings

from nexus_titan.data import dhan_readonly as feed
from nexus_titan.data.dhan_readonly import check

SYMBOLS = ("NIFTY", "BANKNIFTY")


def nearest(raw, day, symbol, spot):
    """Choose by expiry then distance to operator reference, with lower strike on ties."""
    check(symbol in SYMBOLS and type(spot) is int and 1000 <= spot <= 999999)
    check(type(raw) is bytes and 0 < len(raw) <= 100_000_000)
    table = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    choices = set()
    for row in table:
        if (row["SEM_EXM_EXCH_ID"], row["SEM_SEGMENT"], row["SEM_INSTRUMENT_NAME"]) != ("NSE", "D", "OPTIDX"):
            continue
        if row["SEM_CUSTOM_SYMBOL"].split()[:1] != [symbol]:
            continue
        expiry = date.fromisoformat(row["SEM_EXPIRY_DATE"].split()[0])
        strike = Decimal(row["SEM_STRIKE_PRICE"])
        if day <= expiry <= day + timedelta(days=45) and abs(strike - spot) <= spot * Decimal("0.01"):
            choices.add((expiry, abs(strike - spot), strike))
    check(choices)
    expiry, _, strike = min(choices)
    return feed.resolve(raw, day, symbol, expiry, strike)


def spread_diagnostic(pair, first, second):
    """Compare visible asks and later bids. No fills, position or fee assumptions."""
    check(set(first) == set(second) == set(pair.ids))
    cost = proceeds = 0
    for key in pair.ids:
        a, b = first[key], second[key]
        check(a.token == b.token == key and a.traded < b.traded and a.volume < b.volume)
        check(min(a.sell_qty, b.buy_qty) >= pair.lot)
        cost += a.ask * pair.lot
        proceeds += b.bid * pair.lot
    return dict(ask_paise=cost, bid_paise=proceeds, gross_paise=proceeds-cost,
                lot_per_leg=pair.lot, fees_included=False)


def _window(ws, pair, previous, now, diag=None):
    diag = {} if diag is None else diag
    diag["reason"] = "SUBSCRIBE"
    ws.send(json.dumps(dict(RequestCode=21, InstrumentCount=2, InstrumentList=[
        dict(ExchangeSegment="NSE_FNO", SecurityId=str(i)) for i in pair.ids])))
    # Retain partial progress if the transport fails before both legs finish.
    latest = previous
    seen = dict.fromkeys(pair.ids, 0)
    opened = now()
    for _ in range(1024):
        diag["reason"] = "RECEIVE"
        packet = ws.recv()
        if packet == "":
            diag["reason"] = "SOCKET_CLOSED"
            raise ConnectionResetError()
        diag["frames"] = diag.get("frames", 0) + 1
        if type(packet) is bytes:
            diag["bytes"] = len(packet)
            if len(packet) >= 3:
                diag.update(code=packet[0], declared=int.from_bytes(packet[1:3], "little"))
        diag["reason"] = "SESSION_CLOCK"
        received = now()
        diag["reason"] = "WINDOW_TIMEOUT"
        check(received - opened <= timedelta(seconds=15))
        diag["reason"] = "PAIR_GAP"
        check(received - min(t.traded for t in latest.values()) <= timedelta(seconds=5))
        diag["reason"] = "PACKET"
        tick = feed.full(packet, pair, received)
        if tick is None:
            continue
        old = latest[tick.token]
        diag["reason"] = "TIME_REGRESSION"
        check(tick.traded >= old.traded)
        diag["reason"] = "VOLUME_REGRESSION"
        check(tick.volume >= old.volume)
        if tick.traded > old.traded and tick.volume > old.volume:
            seen[tick.token] += 1
        diag["updates"] = list(seen.values())
        latest[tick.token] = tick
        a, b = latest.values()
        if (min(seen.values()) >= 2 and abs(a.traded-b.traded) <= timedelta(seconds=2)
                and received-min(a.traded, b.traded) <= timedelta(seconds=5)):
            return latest, min(seen.values())
    raise feed.StreamDenied("INCOMPLETE_WINDOW")


def _session(client, token, references, clock, pause, result):
    check(type(client) is str and re.fullmatch("[0-9]{1,24}", client))
    check(type(token) is str and re.fullmatch("[A-Za-z0-9._~-]{1,4096}", token))
    check(type(references) is dict and references and set(references) <= set(SYMBOLS))
    check(all(type(v) is int and 1000 <= v <= 999999 for v in references.values()))
    result["stage"] = "MARKET_WINDOW"
    start = last = feed._aware(clock())
    check(time(9, 15) <= start.time() < time(15, 30) and start.weekday() < 5)
    result["stage"] = "PROFILE"
    profile = feed._read("profile", client, token)
    until = min(feed._expiry(profile, client, start), start + timedelta(seconds=150))

    def now():
        nonlocal last
        stamp = feed._aware(clock())
        check(last <= stamp < until and stamp.date() == start.date() and stamp.time() < time(15, 30))
        last = stamp
        return stamp

    now()
    result["stage"] = "MASTER"
    raw = feed._read("master")
    for symbol, spot in references.items():
        result["stage"] = symbol + "_CONTRACT"
        pair = nearest(raw, start.date(), symbol, spot)
        previous = None
        windows = []
        snapshots = []
        retries = 0
        while len(windows) < 2:
            result.pop("stream", None)
            result["stage"] = symbol + "_REST"
            result["attempt"] = len(windows) + retries + 1
            result["reason"] = "SESSION_WINDOW"
            now()
            result["reason"] = "QUOTE_RESPONSE"
            raw_quote = feed._read("quote", client, token, pair.ids)
            result["reason"] = "SESSION_WINDOW"
            received = now()
            result["reason"] = "QUOTE_SCHEMA"
            baseline = feed.rest(raw_quote, pair, received)
            a, b = baseline.values()
            result["reason"] = "PAIR_TIME_SKEW"
            check(abs(a.traded-b.traded) <= timedelta(seconds=2))
            if previous:
                for k, tick in baseline.items():
                    result["reason"] = "TIME_REGRESSION"
                    check(tick.traded >= previous[k].traded)
                    result["reason"] = "VOLUME_REGRESSION"
                    check(tick.volume >= previous[k].volume)
            del result["reason"], result["attempt"]
            previous = baseline
            result["stage"] = symbol + ("_RECONNECT" if windows else "_STREAM")
            diag = result["stream"] = dict(attempt=len(windows)+retries+1, reason="SESSION_CLOCK", frames=0)
            now()
            diag["reason"] = "CONNECT"
            try:
                ws = feed._socket(client, token)
                try:
                    previous, count = _window(ws, pair, baseline, now, diag)
                    diag["reason"] = "CLOSE"
                finally:
                    ws.close()
            except (ConnectionError, TimeoutError) as exc:
                diag["reason"] += "_TIMEOUT" if isinstance(exc, TimeoutError) else "_INTERRUPTED"
                check(retries == 0)
                retries += 1
                pause(2)
                continue
            del result["stream"]
            snapshots.append(dict(previous))
            windows.append(count)
            if len(windows) == 1:
                pause(2)
        stamp = now()
        result["pairs"].append(dict(symbol=symbol, expiry=pair.expiry.isoformat(),
                                    strike=str(pair.strike), as_of=stamp.isoformat(),
                                    diagnostic=spread_diagnostic(pair, *snapshots),
                                    updates=windows, retries=retries, reconnect_verified=True))
        if len(result["pairs"]) < len(references):
            pause(2)
    result.update(status="OBSERVED", stage="DONE")


def observe(client, token, references, *, authorized=False, clock=lambda: datetime.now(feed.IST), pause=sleep):
    """Fail closed and keep only validated contract metadata and window counts."""
    result = dict(schema="dhan-observation.v1", status="BLOCKED", stage="CONSENT", pairs=[],
                  paper_order_authorized=False, live_trading_authorized=False,
                  strategy_promotion_authorized=False, broker_orders_transmitted=0)
    if authorized is True:
        result["stage"] = "INPUT"
        try:
            _session(client, token, references, clock, pause, result)
        except feed.StreamDenied as exc:
            label = exc.args[0] if exc.args else None
            if "stream" in result and type(label) is str and (label in {
                "NON_BINARY", "SHORT_HEADER", "DISCONNECT", "LENGTH_MISMATCH", "SEGMENT",
                "CONTRACT", "UNEXPECTED_PACKET", "TRADE_DATE", "FUTURE_TRADE", "STALE_TRADE",
                "INSUFFICIENT_SIZE", "CROSSED_BOOK", "PRICE_OR_SESSION", "INCOMPLETE_WINDOW",
                "HANDSHAKE",
            } or re.fullmatch(r"DISCONNECT_80[5-9]|HANDSHAKE_[1-5][0-9]{2}", label)):
                result["stream"]["reason"] = label
        except feed.QuoteDenied as exc:
            if result["stage"].endswith("_REST"):
                result["reason"] = exc.public_label()
        except (TimeoutError, OSError) as exc:
            if result["stage"].endswith("_REST"):
                result["reason"] = "TIMEOUT" if isinstance(exc, TimeoutError) else "TRANSPORT"
        except Exception:
            pass  # Never echo upstream URLs, credentials or payloads.
    return result


def main():
    if len(sys.argv) != 1 or not sys.stdin.isatty() or not sys.stdout.isatty():
        return 2
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            if input("Read profile, quotes and two stream windows only. Type FEED > ") != "FEED":
                return 2
            refs = {}
            for symbol in SYMBOLS:
                value = input(symbol + " current index level (whole number, blank skips) > ").strip()
                if value:
                    check(re.fullmatch("[1-9][0-9]{3,5}", value))
                    refs[symbol] = int(value)
            check(refs)
            client = getpass.getpass("Dhan client ID (hidden) > ")
            token = getpass.getpass("Dhan access token (hidden) > ")
            report = observe(client, token, refs, authorized=True)
            del client, token
    except (KeyboardInterrupt, Exception):
        print("CANCELLED")
        return 2
    for row in report["pairs"]:
        print(row["symbol"], "one lot per leg, hypothetical gross paise before fees",
              row["diagnostic"]["gross_paise"])
        print(row["symbol"], row["expiry"], row["strike"], row["as_of"],
              "CE/PE updates", row["updates"], "retries", row["retries"], "RECONNECT PASS")
    if "stream" in report:
        print("STREAM CHECK", json.dumps(report["stream"], separators=(",", ":")))
    if "reason" in report:
        print("REST CHECK", report["attempt"], report["reason"])
    print("TITAN FEED", report["status"], report["stage"], "| 0 orders | disconnected")
    return 0 if report["status"] == "OBSERVED" else 1


if __name__ == "__main__":
    sys.exit(main())
