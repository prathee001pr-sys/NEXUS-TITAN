"""One-shot read-only diagnostics for a dedicated, already authorized DataSession."""
from datetime import timedelta, time
from time import sleep

from nexus_titan.data.kite_readonly import MarketDataDenied
from nexus_titan.data.kite_session import DataSession


def _check(condition):
    if not condition:
        raise MarketDataDenied("Feed gate failed")


def _validate(quote, expected, master, now):
    _check(quote.contract == expected and quote.master_sha256 == master.sha256
           and quote.synthetic is False and quote.source_time.date() == master.date
           and time(9, 15) <= quote.source_time.time() < time(15, 30)
           and quote.source_time <= quote.received_time <= now
           and now - quote.source_time <= timedelta(seconds=5)
           and quote.ask > quote.bid > 0
           and min(quote.bid_qty, quote.ask_qty) >= expected.lot_size)


def probe_pair(session, keys, socket_factory, *, authorized=False, sleeper=sleep, frames=12):
    """Check REST depth then two fresh updates per leg via the existing full feed.

    Consumes the dedicated session and closes it on success or failure. Supply a
    trusted timeout-bounded socket factory. Never returns prices or credentials.
    A successful diagnostic is neither a trading grant nor proof of continuity.
    """
    if authorized is not True or type(session) is not DataSession:
        raise MarketDataDenied("Owner-authorized data session required")
    with session._lock:
        try:
            _check(type(frames) is int and 2 <= frames <= 60)
            _check(type(keys) in (tuple, list) and len(keys) == 2)
            keys = tuple(keys)
            start = session._require()
            _check(time(9, 15) <= start.time() < time(15, 30))
            master = session.instruments()
            _check(master.synthetic is False and master.date == start.date())
            a, b = (master.resolve(k) for k in keys)
            _check({a.kind, b.kind} == {"CE", "PE"} and a.token != b.token
                   and a.underlying == b.underlying and a.underlying in ("NIFTY", "BANKNIFTY")
                   and a.expiry == b.expiry >= master.date and a.strike == b.strike
                   and a.lot_size == b.lot_size)
            contracts = {c.token: c for c in (a, b)}
            sleeper(1.2)
            rest = session.quotes(master, keys)
            _check(len(rest) == 2)
            now = session._require()
            for q, c in zip(rest, (a, b)):
                _validate(q, c, master, now)
            first = {q.contract.token: q.source_time for q in rest}
            session.attach(master, keys, socket_factory)
            last = {}
            counts = dict.fromkeys(contracts, 0)
            for index in range(frames):
                ticks, _ = session.read()
                now = session._require()
                _check(now.date() == master.date and time(9, 15) <= now.time() < time(15, 30)
                       and timedelta(0) <= now - start <= timedelta(seconds=45))
                for tick in ticks:
                    q = tick.quote
                    token = q.contract.token
                    _validate(q, contracts[token], master, now)
                    _check(q.source_time >= first[token])
                    if token not in last or q.source_time > last[token]:
                        counts[token] += 1
                        last[token] = q.source_time
                if min(counts.values()) >= 2 and not session._reader.stale_tokens(now):
                    skew = max(last.values()) - min(last.values())
                    if skew <= timedelta(seconds=2):
                        result = dict(status="PAIR_OBSERVED", frames=index+1,
                                      min_updates=min(counts.values()), skew_seconds=skew.seconds,
                                      paper_order_authorized=False, live_trading_authorized=False,
                                      broker_orders_transmitted=0)
                        break
            else:
                raise MarketDataDenied("Pair timeout")
        except Exception:
            raise MarketDataDenied("Pair preflight failed") from None
        finally:
            try:
                session.close()
            except Exception:
                raise MarketDataDenied("Session cleanup failed") from None
        return result
