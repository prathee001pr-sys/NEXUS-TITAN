"""Server-side Kite login handshake and single-consumer NFO full-mode stream."""
from __future__ import annotations

import json
import secrets
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from threading import Lock
from time import monotonic

from nexus_titan.data.kite_readonly import (
    DepthQuote, IST, MarketDataDenied, _aware, _credential, login_url, parse_quotes,
)
from nexus_titan.data.market_data import Candle


class OwnerLogin:
    """Keep one instance per authenticated owner session. Inject KiteConnect server-side."""

    def __init__(self, api_key, owner_session, *, clock=monotonic):
        self.key = _credential(api_key)
        self._owner = _credential(owner_session)
        self._clock = clock
        self._pending = None
        self._lock = Lock()

    def begin(self):
        state = secrets.token_urlsafe(32)
        with self._lock:
            self._pending = (state, self._clock() + 180)
        return login_url(self.key, state)

    def finish(self, owner_session, query, *, sdk, secret, expected_user):
        # query is a list of parse_qsl pairs, preserving duplicate keys.
        pairs = tuple(query)
        values = dict(pairs)
        with self._lock:
            if (not self._pending or len(values) != len(pairs)
                    or values.get('status') != 'success'
                    or self._clock() >= self._pending[1]
                    or not secrets.compare_digest(self._owner, _credential(owner_session))
                    or not secrets.compare_digest(self._pending[0], _credential(values.get('state')))
                    or sdk.api_key != self.key):
                raise MarketDataDenied("Callback denied")
            token = _credential(values.get('request_token'))
            self._pending = None
        try:
            data = sdk.generate_session(token, api_secret=_credential(secret))
            if data['user_id'] == _credential(expected_user):
                return _credential(data['access_token'])
        except Exception:
            pass
        # SDK can cache a session before returning the profile.
        sdk.set_access_token(None)
        raise MarketDataDenied("Session exchange denied")


@dataclass(frozen=True)
class Tick:
    quote: DepthQuote
    last: Decimal
    volume: int
    traded: datetime


def decode_full(frame, snapshot, received):
    """Decode one complete binary message, rejecting mixed modes atomically."""
    now = _aware(received)
    if type(frame) is not bytes or not 1 <= len(frame) <= 600000:
        raise MarketDataDenied("Invalid frame")
    if len(frame) == 1:
        return ()
    count = int.from_bytes(frame[:2], "big")
    if not 1 <= count <= 3000 or len(frame) != 2 + count * 186:
        raise MarketDataDenied("Bad framing")
    by_token = {c.token: c for c in snapshot.contracts}
    ticks = []
    for offset in range(2, len(frame), 186):
        size, token, ltp = struct.unpack_from(">HII", frame, offset)
        contract = by_token.get(token)
        if size != 184 or contract is None:
            raise MarketDataDenied("Unexpected packet")
        packet = frame[offset+2:offset+186]
        volume, traded, source = (struct.unpack_from(">I", packet, i)[0] for i in (16, 44, 60))
        stamp = datetime.fromtimestamp(source, IST)
        trade = datetime.fromtimestamp(traded, IST)
        last = Decimal(ltp) / 100
        if not last or last % contract.tick_size or trade > stamp or trade.date() != snapshot.date:
            raise MarketDataDenied("Invalid last trade")
        depth = {}
        for side, start in (("buy", 64), ("sell", 124)):
            qty, price = struct.unpack_from(">II", packet, start)
            depth[side] = [dict(quantity=qty, price=str(Decimal(price) / 100))]
        raw = json.dumps(dict(status="success", data={contract.key: dict(
            instrument_token=token, timestamp=stamp.strftime("%Y-%m-%d %H:%M:%S"), depth=depth
        )})).encode()
        quote, = parse_quotes(raw, snapshot, [contract.key], received=now)
        ticks.append(Tick(quote, last, volume, trade))
    return tuple(ticks)


class MinuteFeed:
    """Sampled last-trade candles. First minute after connection is discarded."""

    def __init__(self, snapshot, keys):
        self.snapshot = snapshot
        self.tokens = tuple(snapshot.resolve(k).token for k in keys)
        if not 1 <= len(self.tokens) <= 3000 or len(set(self.tokens)) != len(self.tokens):
            raise MarketDataDenied("Bad subscription")
        self.gaps = 0
        self._state = {}
        self.connected = False

    def subscribe(self, socket):
        self.disconnect()
        socket.send(json.dumps({"a": "subscribe", "v": self.tokens}))
        socket.send(json.dumps({"a": "mode", "v": ["full", self.tokens]}))
        self.connected = True

    def disconnect(self):
        if self.connected:
            self.gaps += 1
        self.connected = False
        self._state.clear()

    def receive(self, frame, received):
        if not self.connected:
            raise MarketDataDenied("Resubscribe first")
        try:
            ticks = decode_full(frame, self.snapshot, received)
            bars, accepted = [], []
            for t in ticks:
                token = t.quote.contract.token
                if token not in self.tokens:
                    raise MarketDataDenied("Unsubscribed token")
                prior = self._state.get(token)
                if prior is None:
                    self._state[token] = (t, None)
                else:
                    old, bar = prior
                    if t == old or (t.quote.payload_sha256 == old.quote.payload_sha256
                                    and (t.volume, t.last, t.traded) == (old.volume, old.last, old.traded)):
                        continue
                    delta = t.volume - old.volume
                    if (delta < 0 or t.traded < old.traded or t.quote.source_time < old.quote.source_time
                            or t.quote.received_time < old.quote.received_time):
                        raise MarketDataDenied("Out-of-order feed")
                    minute = t.traded.replace(second=0, microsecond=0)
                    since = minute - old.traded.replace(second=0, microsecond=0)
                    if not delta and (t.last, t.traded) != (old.last, old.traded):
                        raise MarketDataDenied("Trade without volume")
                    if since > timedelta(minutes=1):
                        self.gaps += 1
                        bar = None
                    elif since:
                        if bar:
                            bars.append((token, bar))
                        price = float(t.last)
                        bar = Candle(minute.isoformat(), price, price, price, price, delta)
                    elif delta and bar:
                        price = float(t.last)
                        bar = Candle(bar.timestamp, bar.open, max(bar.high, price),
                                     min(bar.low, price), price, bar.volume + delta)
                    self._state[token] = (t, bar)
                accepted.append(t)
            return tuple(accepted), tuple(bars)
        except Exception:
            self.disconnect()
            raise


class TransportInterrupted(MarketDataDenied):
    """Only an interrupted receive is eligible for automatic reconnect."""


class StreamReader:
    """Consume a caller-owned, authenticated socket. Never open or persist credentials."""

    def __init__(self, feed):
        self.feed = feed
        self.socket = None
        self.last = {}
        self.attempts = 0

    def attach(self, socket):
        self.close()
        self.socket = socket
        try:
            self.feed.subscribe(socket)
        except Exception:
            self.close()
            raise

    def close(self):
        old, self.socket = self.socket, None
        self.feed.disconnect()
        self.last.clear()
        if old is not None:
            old.close()

    def read(self, clock):
        if self.socket is None:
            raise MarketDataDenied("No authenticated stream")
        try:
            try:
                frame = self.socket.recv()
            except (TimeoutError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                raise TransportInterrupted("Receive interrupted") from None
            if type(frame) is str:
                # Text events may include private order details. Do not forward them.
                if len(frame) > 65536 or json.loads(frame).get("type") != "message":
                    raise MarketDataDenied("Unexpected stream event")
                return (), ()
            ticks, bars = self.feed.receive(frame, clock())
            for tick in ticks:
                self.last[tick.quote.contract.token] = tick.quote.source_time
            if ticks:
                self.attempts = 0
            return ticks, bars
        except TransportInterrupted:
            self.attempts += 1
            self.close()
            raise
        except Exception:
            self.attempts += 1
            self.close()
            raise MarketDataDenied("Stream interrupted") from None

    def stale_tokens(self, now):
        now = _aware(now)
        return tuple(t for t in self.feed.tokens if t not in self.last
                     or not timedelta(0) <= now-self.last[t] <= timedelta(seconds=5))

    def retry_delay(self):
        return min(60, 2 ** min(6, self.attempts))
