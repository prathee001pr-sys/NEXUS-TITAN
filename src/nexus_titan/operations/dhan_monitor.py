"""Foreground Dhan diagnostic. No trading client or background service."""
from datetime import datetime, time, timedelta
import getpass
import json
import os
from pathlib import Path
import re
import sys
from http.client import RemoteDisconnected
import socket
import ssl
import tempfile
from time import sleep
import warnings

from nexus_titan.data import dhan_readonly as feed
from nexus_titan.data.dhan_readonly import check
from nexus_titan.data.dhan_recovery import nearest, SYMBOLS
from nexus_titan.operations import dhan_shadow as book

INITIAL = 10_000_000  # INR 100,000, simulated only
LOSS_LIMIT = 100_000  # INR 1,000, evaluated after each closed replay


def save(path, report):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(report, f, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def regression(old, tick, name, source):
    seconds = (tick.traded-old.traded)//timedelta(seconds=1)
    volume = tick.volume-old.volume
    if seconds >= 0 and volume >= 0:
        return None
    cause = "BOTH" if seconds < 0 and volume < 0 else "TIME" if seconds < 0 else "VOLUME"
    return dict(gap=cause+"_"+name, delta=dict(source=source, seconds=seconds, volume=volume))


def fresh(ws, mapping, latest, now, report, after=None, on_gap=None):
    seen = dict.fromkeys(mapping, 0)
    opened = now()
    recovering = False
    regressions = set()
    names = {k: pair.symbol+("_CE" if pair.ids[0] == k else "_PE") for k, pair in mapping.items()}

    def gap(key, cause):
        nonlocal recovering
        report["stage"] = "STALE_GAP"
        if on_gap is None:
            raise TimeoutError()
        if not recovering:
            recovering = True
            seen.update(dict.fromkeys(mapping, 0))
            report["gap"] = cause+"_"+names[key]
            on_gap(dict(report, status="PAUSED"))
        seen[key] = 0

    def check_age(stamp):
        for k, tick in latest.items():
            if stamp - tick.traded > timedelta(seconds=5):
                gap(k, "AGE")

    check_age(opened)
    for _ in range(8192):
        report["stage"] = "RECEIVE"
        now()
        packet = ws.recv()
        if packet == "":
            raise feed.StreamTransport("SOCKET_CLOSED")
        stamp = now()
        check_age(stamp)
        if stamp-opened > timedelta(seconds=30 if on_gap else 15):
            report["stage"] = "STALE_GAP"
            if on_gap and not recovering:
                key = min(seen, key=seen.get)
                report["gap"] = ("UPDATES_" if seen[key] < 2 else "SKEW_")+names[key]
            raise TimeoutError()
        report["stage"] = "FRAME"
        check(type(packet) is bytes and len(packet) >= 8)
        key = int.from_bytes(packet[4:8], "little")
        if packet[0] == 50:
            feed.full(packet, next(iter(mapping.values())), stamp)
        check(key in mapping)
        try:
            tick = feed.full(packet, mapping[key], stamp)
        except feed.StreamDenied as error:
            if on_gap is None or error.args != ("STALE_TRADE",):
                raise
            gap(key, "PACKET")
            continue
        if tick is None:
            continue
        old = latest[key]
        report["stage"] = "REGRESSION"
        fault = regression(old, tick, names[key], "WS")
        if fault:
            check(on_gap is not None)
            # Even repeated bad packets invalidate all confirmations. Count only
            # distinct offending pairs against the same accepted watermark.
            seen.update(dict.fromkeys(mapping, 0))
            recovering = True
            report["gap"] = fault["gap"]
            identity = (key, old.traded, old.volume, tick.traded, tick.volume)
            if identity not in regressions:
                regressions.add(identity)
                on_gap(dict(report, status="PAUSED", **fault))
                if len(regressions) >= 3:
                    raise TimeoutError()
            continue
        if tick.traded == old.traded and tick.volume == old.volume:
            continue
        report["stage"] = "VALIDATION"
        if tick.traded > old.traded and tick.volume > old.volume:
            seen[key] += 1
        latest[key] = tick
        if min(seen.values()) < 2 or (after and min(t.traded for t in latest.values()) <= after):
            continue
        pairs = tuple(dict.fromkeys(mapping.values()))
        if all(abs(latest[a].traded-latest[b].traded) <= timedelta(seconds=2)
               for a, b in (p.ids for p in pairs)):
            snap = book.capture(pairs, latest, stamp)
            book.validate(snap)
            report.pop("gap", None)
            return snap
    report["stage"] = "STALE_GAP"
    raise TimeoutError()


class EmergencyStop(Exception):
    """A latched simulation halt. No retry."""


def profile_failure(error):
    """Fixed labels only; never expose a URL, token, or upstream payload."""
    if isinstance(error, feed.ProfileDenied):
        code = error.args[0] if len(error.args) == 1 else None
        if type(code) is int and 100 <= code <= 599:
            return "PROFILE_HTTP_"+str(code), code in (502, 503, 504)
        return "PROFILE_HTTP_ERROR", False
    if isinstance(error, ssl.SSLError):
        return "PROFILE_TLS", False
    if isinstance(error, TimeoutError):
        return "PROFILE_TIMEOUT", True
    if isinstance(error, socket.gaierror):
        return "PROFILE_DNS", error.errno == socket.EAI_AGAIN
    if isinstance(error, (ConnectionError, RemoteDisconnected)):
        return "PROFILE_TRANSPORT", True
    if isinstance(error, OSError):
        return "PROFILE_TRANSPORT", False
    return "PROFILE_VALIDATION", False


def recheck_profile(client, token, now, pause, out, *, retry):
    """One bounded retry of read-only profile transport failures, never renew."""
    for attempt in range(2 if retry else 1):
        now()  # Guard, expiry, clock and session cutoff have priority.
        try:
            raw = feed._read("profile", client, token)
        except Exception as error:
            label, transient = profile_failure(error)
            if not retry or attempt or not transient:
                out["reason"] = label
                raise ValueError() from None
            for _ in range(2):
                pause(1)
                now()
            continue
        stamp = now()
        try:
            expiry = feed._expiry(raw, client, stamp)
        except Exception as error:
            out["reason"] = profile_failure(error)[0]
            raise ValueError() from None
        out.pop("reason", None)
        return expiry


def baseline(client, token, pairs, latest, now, pause, publish, out, *, retry):
    """Commit only complete four-leg snapshots. No cross-request leg mixing."""
    ids = tuple(key for pair in pairs for key in pair.ids)
    for attempt in range(1, 7):
        out.pop("delay", None)
        now()
        raw = feed._read("quote", client, token, ids)
        stamp = now()
        check(raw["status"] == "success" and set(raw["data"]) == {"NSE_FNO"})
        rows = raw["data"]["NSE_FNO"]
        check(set(rows) == set(map(str, ids)))
        stale = []
        skew = []
        for pair in pairs:
            times = []
            for key, side in zip(pair.ids, ("CE", "PE"), strict=True):
                t = feed.quote_time(rows[str(key)], pair, stamp)
                times.append(t)
                age = stamp-t
                if age > timedelta(seconds=5):
                    stale.append((age, pair.symbol+"_"+side))
            delta = abs(times[0]-times[1])
            if delta > timedelta(seconds=2):
                skew.append((delta, pair.symbol+"_PAIR"))
        if stale or skew:
            reason = "STALE_TRADE" if stale else "PAIR_TIME_SKEW"
            age, leg = max(stale or skew)
            out["delay"] = dict(reason=reason, leg=leg, ms=age//timedelta(milliseconds=1), attempt=attempt)
            if not retry or attempt == 6:
                out["reason"] = reason
                raise ValueError()
            publish(dict(out, stage="REST_WAIT", status="PAUSED"))
            for _ in range(2):
                pause(1)
                now()
            continue
        candidate = {}
        fault = None
        for pair in pairs:
            subset = {str(k): rows[str(k)] for k in pair.ids}
            base = feed.rest(dict(status="success", data={"NSE_FNO": subset}), pair, stamp)
            for key, tick in base.items():
                if key in latest:
                    name = pair.symbol + ("_CE" if key == pair.ids[0] else "_PE")
                    fault = fault or regression(latest[key], tick, name, "REST")
                candidate[key] = tick
        book.validate(book.capture(pairs, candidate, stamp))
        if fault:
            if not retry:
                raise ValueError()
            publish(dict(out, stage="REST_WAIT", status="PAUSED", **fault))
            if attempt == 6:
                out.update(stage="REGRESSION", gap=fault["gap"])
                raise ValueError()
            for _ in range(2):
                pause(1)
                now()
            continue
        out.pop("delay", None)
        return candidate


RETRY_STAGES = frozenset(("CONNECT", "SUBSCRIBE", "RECEIVE", "STALE_GAP", "REGRESSION"))
MAX_RECONNECTS = 2


def transport_reason(stage, error):
    """Only retry transport-stage errors; never retry strategy/journal/validation errors."""
    if stage not in RETRY_STAGES:
        return None
    if stage == "STALE_GAP":
        return "FRESHNESS_WINDOW"
    if stage == "REGRESSION":
        return "REGRESSION_LIMIT"
    if isinstance(error, feed.StreamTransport):
        return error.label
    if isinstance(error, TimeoutError):
        return "SOCKET_TIMEOUT"
    if isinstance(error, ConnectionError):
        return "SOCKET_RESET"
    return None


def reconnect_wait(now, pause):
    """Check stop, clock and credentials before and through a bounded pause."""
    now()
    for _ in range(2):
        pause(1)
        now()


def run(client, token, refs, *, consent=False, watch=False, clock=lambda: datetime.now(feed.IST),
        pause=sleep, publish=lambda report: None, guard=None, observer=None):
    out = dict(schema="dhan-shadow.v1", status="BLOCKED", stage="CONSENT", cycles=[],
               samples=0, retries=0, connections=0, broker_orders_transmitted=0,
               live_trading_authorized=False, paper_order_authorized=False,
               strategy_promotion_authorized=False, simulation_only=True,
               initial_paise=INITIAL, loss_limit_paise=LOSS_LIMIT, schedule=book.CONFIG.version,
               slippage_paise_per_unit=book.SLIP, brokerage_rupees=book.CONFIG.option_brokerage_flat)
    try:
        check(consent is True and type(watch) is bool)
        if observer is not None:
            check(watch and guard is not None)
        out["stage"] = "INPUT"
        check(re.fullmatch("[0-9]{1,24}", client) and re.fullmatch("[A-Za-z0-9._~-]{1,4096}", token))
        check(set(refs) == set(SYMBOLS))
        check(all(type(n) is int and 1000 <= n <= 999999 for n in refs.values()))
        out["stage"] = "SESSION"
        start = last = feed._aware(clock())
        check(start.weekday() < 5 and time(9, 15) <= start.time() < time(15, 30))
        if guard is not None:
            guard.poll()
        out["stage"] = "PROFILE"
        try:
            expiry = feed._expiry(feed._read("profile", client, token), client, start)
        except Exception as error:
            out["reason"] = profile_failure(error)[0]
            raise ValueError() from None
        deadline = start+timedelta(seconds=1800 if watch else 150)
        if observer is not None:
            deadline = start.replace(hour=15, minute=30, second=0, microsecond=0)

            if expiry <= deadline:
                out["stage"] = "COVERAGE_SHORT"
                return out

        def now():
            nonlocal last
            if guard is not None:
                guard.poll()
            t = feed._aware(clock())
            if t < last or t.date() != start.date():
                out["stage"] = "CLOCK_INVALID"
                raise ValueError()
            if t >= expiry:
                out["stage"] = "SESSION_EXPIRED"
                raise ValueError()
            if t >= deadline or t.time() >= time(15, 30):
                out["stage"] = "SESSION_END"
                raise ValueError()
            last = t
            return t

        def publish_checked(event):
            # A journal/report sink error is not a connection failure, even if
            # it happens while publishing a stale-gap or regression pause.
            try:
                publish(event)
            except (ConnectionError, TimeoutError):
                out.update(stage="STRATEGY", reason="JOURNAL_WRITE")
                raise ValueError() from None

        out["stage"] = "CONTRACTS"
        master = feed._read("master")
        pairs = [nearest(master, start.date(), name, refs[name]) for name in SYMBOLS]
        mapping = {key: pair for pair in pairs for key in pair.ids}
        check(len(mapping) == 4)
        latest = {}
        while True:
            now()
            if observer is not None and out["retries"]:
                out["stage"] = "REAUTH"
                out.pop("reason", None)
                expiry = recheck_profile(client, token, now, pause, out, retry=True)
                now()
                if expiry <= deadline:
                    out["stage"] = "COVERAGE_SHORT"
                    return out
            out["stage"] = "REST"
            out.pop("gap", None)
            latest = baseline(client, token, pairs, latest, now, pause, publish_checked, out,
                              retry=observer is not None)
            out["stage"] = "CONNECT"
            now()
            try:
                ws = feed._socket(client, token)
                try:
                    out["connections"] += 1
                    out["stage"] = "SUBSCRIBE"
                    now()
                    ws.send(json.dumps(dict(RequestCode=21, InstrumentCount=4, InstrumentList=[
                        dict(ExchangeSegment="NSE_FNO", SecurityId=str(k)) for k in mapping])))
                    first = None
                    while True:
                        after = datetime.fromisoformat(first["received"]) if first else None
                        try:
                            snap = fresh(ws, mapping, latest, now, out, after, publish_checked if observer is not None else None)
                        except feed.StreamDenied as error:
                            if observer is None or error.args != ("STALE_TRADE",):
                                raise
                            out["stage"] = "STALE_GAP"
                            raise TimeoutError() from None
                        out["samples"] += 1
                        out["as_of"] = snap["received"]
                        out["stage"] = "MONITOR"
                        if observer is not None:
                            out["stage"] = "STRATEGY"
                            guard.poll()
                            if observer(snap):
                                out.update(status="HALTED", stage="LOSS_LIMIT")
                                return out
                            continue
                        if len(out["cycles"]) < 2:
                            if first is None:
                                first = snap
                            else:
                                out["stage"] = "REPLAY"
                                cash = out.get("audit", {}).get("cash", INITIAL)
                                candidate = out["cycles"] + [book.replay(first, snap, cash)]
                                audit = book.audit(candidate, INITIAL, LOSS_LIMIT)
                                out.update(cycles=candidate, audit=audit)
                                first = None
                                if guard is not None:
                                    guard.closed(out)
                                if audit["loss_stop"]:
                                    out.update(status="HALTED", stage="LOSS_LIMIT")
                                    return out
                                if len(candidate) == 1:
                                    break
                                if not watch:
                                    out.update(status="RECONCILED", stage="DONE")
                                    return out
                        publish_checked(dict(out, status="OBSERVING"))
                finally:
                    try:
                        ws.close()
                    except Exception:
                        out.update(status="BLOCKED", stage="CLOSE")
                        raise ValueError() from None
            except (ConnectionError, TimeoutError) as error:
                reason = transport_reason(out["stage"], error)
                if reason is None:
                    raise
                out["reason"] = reason
                # Preserve terminal reason when budget is exhausted; never reset the
                # two-reconnect lifetime budget after a successful quote.
                if out["retries"] >= MAX_RECONNECTS:
                    return out
                now()
                out["retries"] += 1
                if out["stage"] != "REGRESSION":
                    publish_checked(dict(out, status="PAUSED"))
                out.pop("reason", None)
            out["stage"] = "RECONNECT"
            publish_checked(dict(out, status="PAUSED"))
            reconnect_wait(now, pause)
    except EmergencyStop:
        out.update(status="HALTED", stage="EMERGENCY")
    except KeyboardInterrupt:
        out.update(status="HALTED", stage="MANUAL")
    except feed.QuoteDenied as error:
        out["reason"] = error.public_label()
    except feed.StreamDenied as error:
        label = error.args[0] if len(error.args) == 1 else None
        if type(label) is str and (label in ("STALE_TRADE", "FUTURE_TRADE", "INSUFFICIENT_SIZE",
                                            "LENGTH_MISMATCH", "UNEXPECTED_PACKET", "CROSSED_BOOK",
                                            "DISCONNECT", "HANDSHAKE") or
                                    re.fullmatch(r"DISCONNECT_80[5-9]|HANDSHAKE_[1-5][0-9]{2}", label)):
            out["reason"] = label
    except Exception:
        if watch and out["stage"] == "SESSION_END" and (observer is not None or len(out["cycles"]) == 2):
            out["status"] = "STOPPED"
    return out


def verify(path):
    report = json.loads(path.read_text(), object_pairs_hook=feed._pairs)
    check(report["schema"] == "dhan-shadow.v1" and report["simulation_only"] is True)
    check(report["broker_orders_transmitted"] == 0 and report["live_trading_authorized"] is False
          and report["paper_order_authorized"] is False and report["strategy_promotion_authorized"] is False)
    check(len(report["cycles"]) == 2 and report["connections"] >= 2 and report["samples"] >= 4)
    check((report["status"], report["stage"]) in (("RECONCILED", "DONE"), ("STOPPED", "SESSION_END")))
    check(report["initial_paise"] == INITIAL and report["loss_limit_paise"] == LOSS_LIMIT)
    check(report["schedule"] == book.CONFIG.version and report["slippage_paise_per_unit"] == book.SLIP)
    check(report["brokerage_rupees"] == book.CONFIG.option_brokerage_flat)
    audit = book.audit(report["cycles"], INITIAL, LOSS_LIMIT)
    check(report["audit"] == audit and not audit["loss_stop"])
    return audit


def main():
    import resource
    import fcntl
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    path = Path("shadow-report.json")
    try:
        if sys.argv[1:] == ["--audit"]:
            print("OFFLINE AUDIT PASS (paise)", verify(path))
            return 0
        check(len(sys.argv) == 1 and sys.stdin.isatty() and sys.stdout.isatty())
        print("Read only. SHADOW = 2 replay cycles. WATCH = also monitor up to 30 min. Ctrl+C stops.")
        mode = input("Type SHADOW or WATCH > ")
        check(mode in ("SHADOW", "WATCH"))
        refs = {symbol: int(input(symbol+" index (whole number) > ")) for symbol in SYMBOLS}
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            client = getpass.getpass("Dhan client ID (hidden) > ")
            token = getpass.getpass("Dhan token (hidden) > ")

        def publish(report):
            save(path, report)
            print(report["status"], report["stage"], "samples", report["samples"], flush=True)

        lock = open("shadow.lock", "a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.exists():
            path.rename("shadow-"+datetime.now().strftime("%Y%m%d-%H%M%S-%f")+".json")
        result = run(client, token, refs, consent=True, watch=mode == "WATCH", publish=publish)
        del token, client
        publish(result)
        print("SHADOW", result["status"], result["stage"], result.get("reason", ""),
              "retries", result["retries"], "| 0 broker orders")
        for i, item in enumerate(result["cycles"], 1):
            print("Round", i, "INR", " ".join(f"{k}={item[k]/100:.2f}" for k in
                  ("gross", "slippage", "fees", "net", "exposure", "closing")))
        if result["status"] in ("RECONCILED", "STOPPED"):
            print("DISK AUDIT PASS (paise)", verify(path))
            return 0
        return 1
    except (Exception, KeyboardInterrupt):
        print("CANCELLED OR AUDIT BLOCKED")
        return 2
    finally:
        if "lock" in locals():
            lock.close()


if __name__ == "__main__":
    sys.exit(main())
