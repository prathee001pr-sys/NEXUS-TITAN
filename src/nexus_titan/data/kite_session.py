"""Owner-scoped in-memory data session. No broker order methods."""
from datetime import datetime, timedelta
from threading import RLock

from nexus_titan.data.kite_readonly import IST, KiteReadOnlyClient, MarketDataDenied, _aware, _credential
from nexus_titan.data.kite_stream import MinuteFeed, StreamReader


class DataSession:
    """Use a dedicated server-side session and a trusted socket factory with a bounded timeout."""

    def __init__(self, api_key, *, clock=lambda: datetime.now(IST)):
        self._key = _credential(api_key)
        self._clock = clock
        self._lock = RLock()
        self._client = self._reader = self._until = None

    def activate(self, login, owner, pairs, *, sdk, secret, expected_user, authorized=False):
        with self._lock:
            if authorized is not True or login.key != self._key:
                raise MarketDataDenied("Read-only authorization required")
            self.close()
            start = _aware(self._clock())
            try:
                token = login.finish(owner, pairs, sdk=sdk, secret=secret, expected_user=expected_user)
            finally:
                sdk.set_access_token(None)
            self._until = (start + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
            self._client = KiteReadOnlyClient(self._key, token, authorized=True)
            self._require()

    def close(self):
        with self._lock:
            reader, self._reader = self._reader, None
            self._until = None
            if self._client is not None:
                self._client.authorized = False
                self._client.access_token = ""
                self._client = None
            if reader is not None:
                reader.close()

    def _require(self):
        now = _aware(self._clock())
        if self._client is None or now >= self._until:
            self.close()
            raise MarketDataDenied("Reauthentication required")
        return now

    def _guarded(self, operation):
        with self._lock:
            now = self._require()
            try:
                result = operation(now)
                self._require()
                return result
            except Exception:
                self.close()
                raise MarketDataDenied("Data session paused") from None

    def instruments(self):
        return self._guarded(lambda now: self._client.instruments(as_of=now.date()))

    def quotes(self, master, keys):
        return self._guarded(lambda now: self._client.quotes(master, keys))

    def attach(self, master, keys, socket_factory):
        def connect(now):
            if master.synthetic is not False or master.date != now.date():
                raise MarketDataDenied("Current market snapshot required")
            if self._reader:
                self._reader.close()
            self._reader = StreamReader(MinuteFeed(master, keys))
            self._reader.attach(socket_factory(self._key, self._client.access_token))
        self._guarded(connect)

    def read(self):
        def receive(now):
            if not self._reader or now.date() != self._reader.feed.snapshot.date:
                raise MarketDataDenied("Current subscription required")
            return self._reader.read(self._clock)
        return self._guarded(receive)

    def read_recovering(self, socket_factory, *, sleeper, retries=3):
        """Retry only transport disconnects, with a fresh subscription and no prior bars.

        Caller supplies a trusted, timeout-bounded socket factory. Auth failures,
        invalid packets, expiry and changed sessions always require intervention.
        """
        if type(retries) is not int or not 0 <= retries <= 5:
            raise MarketDataDenied("Invalid retry count")
        with self._lock:
            self._require()
            original = self._reader
            client = self._client
            if original is None:
                raise MarketDataDenied("No active stream")
        for attempt in range(retries+1):
            with self._lock:
                now = self._require()
                if self._reader is not original or self._client is not client:
                    raise MarketDataDenied("Stream replaced")
                if now.date() != original.feed.snapshot.date:
                    self.close()
                    raise MarketDataDenied("Daily instrument refresh required")
                try:
                    if attempt:
                        original.attach(socket_factory(self._key,client.access_token))
                    result = original.read(self._clock)
                    self._require()
                    return result
                except Exception as exc:
                    from nexus_titan.data.kite_stream import TransportInterrupted
                    if (type(exc) not in (TransportInterrupted, TimeoutError, ConnectionResetError,
                                          ConnectionAbortedError, BrokenPipeError)
                            or attempt == retries):
                        self.close()
                        raise MarketDataDenied("Stream paused") from None
            try:
                sleeper(2**attempt)
            except Exception:
                with self._lock:
                    if self._client is client and self._reader is original:
                        self.close()
                raise MarketDataDenied("Reconnect interrupted") from None
