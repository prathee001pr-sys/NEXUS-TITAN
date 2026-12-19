"""Read-only Kite quote boundary. No order endpoint, no login automation."""
from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import gzip
import hashlib
import io
import json
import re
import ssl
import time
import threading
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

IST = timezone(timedelta(hours=5, minutes=30))
MAX_CSV = 24 * 1024 * 1024
MAX_QUOTE = 2 * 1024 * 1024
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,79}")
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{1,256}")


class MarketDataDenied(ValueError):
    pass


def _positive(value):
    try:
        if isinstance(value, bool):
            raise ValueError
        result = Decimal(str(value))
        if not result.is_finite() or not 0 < result <= 10**9 or result.as_tuple().exponent < -8:
            raise ValueError
        return result
    except (InvalidOperation, ValueError, TypeError):
        raise MarketDataDenied("Invalid market number") from None


def _integer(value, *, zero=False):
    if type(value) is str and re.fullmatch(r"[0-9]{1,10}", value):
        value = int(value)
    if type(value) is not int or not int(not zero) <= value <= 2**32-1:
        raise MarketDataDenied("Invalid market integer")
    return value


def _aware(value):
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise MarketDataDenied("Explicit timezone required")
    return value.astimezone(IST)


@dataclass(frozen=True)
class KiteContract:
    token: int
    symbol: str
    underlying: str
    expiry: date
    strike: Decimal | None
    kind: str
    lot_size: int
    tick_size: Decimal

    @property
    def key(self):
        return "NFO:" + self.symbol


@dataclass(frozen=True)
class KiteSnapshot:
    date: date
    sha256: str
    contracts: tuple[KiteContract, ...]
    synthetic: bool

    def resolve(self, key):
        match = [row for row in self.contracts if row.key == key]
        if len(match) != 1:
            raise MarketDataDenied("Missing or ambiguous contract in pinned snapshot")
        return match[0]


def parse_instruments(raw: bytes, as_of: date, *, synthetic: bool):
    """Parse an as-of NFO master; token identities are scoped to its content hash."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_CSV or type(as_of) is not date or type(synthetic) is not bool:
        raise MarketDataDenied("Invalid master input")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""))
    required = {"instrument_token", "tradingsymbol", "name", "expiry", "strike", "tick_size",
                "lot_size", "instrument_type", "segment", "exchange"}
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or not required <= set(reader.fieldnames):
        raise MarketDataDenied("Invalid master schema")
    contracts, keys, tokens = [], set(), set()
    for row in reader:
        if None in row or any(v is None for v in row.values()):
            raise MarketDataDenied("Malformed instrument row")
        if row["exchange"] != "NFO" or row["instrument_type"] not in ("CE", "PE", "FUT"):
            continue
        kind = row["instrument_type"]
        if row["segment"] != ("NFO-FUT" if kind == "FUT" else "NFO-OPT"):
            raise MarketDataDenied("Invalid segment")
        if not SYMBOL.fullmatch(row["tradingsymbol"]) or not SYMBOL.fullmatch(row["name"]):
            raise MarketDataDenied("Invalid contract identity")
        expiry = date.fromisoformat(row["expiry"])
        if expiry < as_of:
            continue
        c = KiteContract(_integer(row["instrument_token"]), row["tradingsymbol"], row["name"],
                         expiry, None if kind == "FUT" else _positive(row["strike"]), kind,
                         _integer(row["lot_size"]), _positive(row["tick_size"]))
        if c.key in keys or c.token in tokens:
            raise MarketDataDenied("Duplicate contract or token")
        contracts.append(c)
        keys.add(c.key)
        tokens.add(c.token)
    if not contracts:
        raise MarketDataDenied("No eligible derivative contracts")
    return KiteSnapshot(as_of, hashlib.sha256(raw).hexdigest(), tuple(contracts), synthetic)


@dataclass(frozen=True)
class DepthQuote:
    contract: KiteContract
    master_sha256: str
    source_time: datetime
    received_time: datetime
    bid: Decimal
    ask: Decimal
    bid_qty: int
    ask_qty: int
    synthetic: bool
    payload_sha256: str


def _pairs(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise MarketDataDenied("Duplicate JSON key")
        obj[k] = v
    return obj


def parse_quotes(raw: bytes, snapshot: KiteSnapshot, keys, *, received: datetime):
    """Reject missing, stale, crossed, wrong-token and wrong-day depth snapshots."""
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_QUOTE:
        raise MarketDataDenied("Invalid quote payload")
    keys = tuple(keys)
    if not 1 <= len(keys) <= 250 or len(set(keys)) != len(keys):
        raise MarketDataDenied("Invalid quote selection")
    requested = {key: snapshot.resolve(key) for key in keys}
    now = _aware(received)
    if now.date() != snapshot.date:
        raise MarketDataDenied("Master date mismatch")
    envelope = json.loads(raw, object_pairs_hook=_pairs, parse_float=Decimal)
    if not isinstance(envelope, dict) or envelope.get("status") != "success" or type(envelope.get("data")) is not dict:
        raise MarketDataDenied("Unsuccessful quote response")
    if set(envelope["data"]) != set(requested):
        raise MarketDataDenied("Missing or unexpected quote")
    result = []
    digest = hashlib.sha256(raw).hexdigest()
    for key, contract in requested.items():
        q = envelope["data"][key]
        if _integer(q["instrument_token"]) != contract.token:
            raise MarketDataDenied("Token mismatch")
        stamp = datetime.strptime(q["timestamp"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
        if stamp.date() != snapshot.date or not timedelta(0) <= now - stamp <= timedelta(seconds=5):
            raise MarketDataDenied("Stale or future quote")
        bid, ask = q["depth"]["buy"][0], q["depth"]["sell"][0]
        b, a = _positive(bid["price"]), _positive(ask["price"])
        if b >= a or b % contract.tick_size or a % contract.tick_size:
            raise MarketDataDenied("Crossed, locked or off-tick quote")
        result.append(DepthQuote(contract, snapshot.sha256, stamp, now, b, a,
                                 _integer(bid["quantity"], zero=True), _integer(ask["quantity"], zero=True),
                                 snapshot.synthetic, digest))
    return tuple(result)


def _credential(value):
    if type(value) is not str or not CREDENTIAL.fullmatch(value):
        raise MarketDataDenied("Invalid credential format")
    return value


def login_url(api_key: str, state: str):
    """Owner-initiated login link only. Callback binding/exchange is not installed."""
    return "https://kite.zerodha.com/connect/login?" + urlencode({
        "v": "3", "api_key": _credential(api_key),
        "redirect_params": urlencode({"state": _credential(state)})})


def session_checksum(api_key, request_token, api_secret):
    return hashlib.sha256("".join(map(_credential, (api_key, request_token, api_secret))).encode()).hexdigest()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass(repr=False)
class KiteReadOnlyClient:
    """A data-only client. Owner must separately authorize a real connection."""
    api_key: str = field(repr=False)
    access_token: str = field(repr=False)
    authorized: bool = False
    _last: float = field(init=False, default=-1e9, repr=False)
    _lock: object = field(init=False, default_factory=threading.Lock, repr=False)

    def _get(self, path, keys=()):
        if self.authorized is not True:
            raise MarketDataDenied("Read-only connection not authorized")
        if path not in ("/instruments/NFO", "/quote"):
            raise MarketDataDenied("Endpoint denied")
        key, token = _credential(self.api_key), _credential(self.access_token)
        with self._lock:
            if time.monotonic() - self._last < 1.1:
                raise MarketDataDenied("Local request throttle")
            self._last = time.monotonic()
        url = "https://api.kite.trade" + path
        if keys:
            url += "?" + urlencode([("i", v) for v in keys])
        request = Request(url, method="GET", headers={"X-Kite-Version": "3",
                          "Authorization": "token " + key + ":" + token, "Accept-Encoding": "identity"})
        opener = build_opener(_NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))
        limit = MAX_CSV if path == "/instruments/NFO" else MAX_QUOTE
        try:
            with opener.open(request, timeout=8) as response:
                if response.status != 200 or response.geturl() != url:
                    raise MarketDataDenied("Unexpected response")
                encoding = response.headers.get("Content-Encoding", "identity").lower()
                if encoding not in ("identity", "gzip"):
                    raise MarketDataDenied("Unsupported response encoding")
                packed = response.read(limit+1)
                if len(packed) > limit:
                    raise MarketDataDenied("Response exceeds bound")
                if encoding == "gzip" or packed.startswith(b"\x1f\x8b"):
                    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
                        result = stream.read(limit+1)
                else:
                    result = packed
        except (HTTPError, URLError, TimeoutError, OSError, EOFError):
            raise MarketDataDenied("Market request failed; inspect connectivity or reauthenticate") from None
        if len(result) > limit:
            raise MarketDataDenied("Response exceeds bound")
        return result

    def instruments(self, *, as_of):
        if as_of != datetime.now(IST).date():
            raise MarketDataDenied("Master request requires current IST date")
        return parse_instruments(self._get("/instruments/NFO"), as_of, synthetic=False)

    def quotes(self, snapshot, keys):
        keys = tuple(keys)
        if snapshot.synthetic or not 1 <= len(keys) <= 250 or len(set(keys)) != len(keys):
            raise MarketDataDenied("Invalid live quote request")
        for key in keys:
            snapshot.resolve(key)
        if snapshot.date != datetime.now(IST).date():
            raise MarketDataDenied("Master date mismatch")
        return parse_quotes(self._get("/quote", keys), snapshot, keys, received=datetime.now(IST))
