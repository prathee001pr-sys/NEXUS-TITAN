"""Server-side, owner-initiated, one-use Kite pair check. Never log callback URLs."""
import json
from http.client import HTTPSConnection
from threading import Lock
from urllib.parse import urlencode

from nexus_titan.data.kite_preflight import probe_pair
from nexus_titan.data.kite_readonly import MarketDataDenied, _credential, _pairs, session_checksum
from nexus_titan.data.kite_session import DataSession
from nexus_titan.data.kite_stream import OwnerLogin


class _Exchange:
    """Minimal SDK interface for OwnerLogin. No cached session or order methods."""

    def __init__(self, key):
        self.api_key = _credential(key)

    def set_access_token(self, token):
        if token is not None:
            raise MarketDataDenied("Session caching disabled")

    def generate_session(self, token, *, api_secret):
        checksum = session_checksum(self.api_key, token, api_secret)
        payload = urlencode(dict(api_key=self.api_key, request_token=token, checksum=checksum))
        conn = HTTPSConnection("api.kite.trade", timeout=8)
        try:
            conn.request("POST", "/session/token", body=payload,
                         headers={"X-Kite-Version": "3", "Content-Type": "application/x-www-form-urlencoded"})
            response = conn.getresponse()
            if response.status != 200:
                raise MarketDataDenied("Token exchange denied")
            raw = response.read(65537)
            if len(raw) > 65536:
                raise MarketDataDenied("Response too large")
            parsed = json.loads(raw, object_pairs_hook=_pairs)
            if parsed["status"] != "success":
                raise MarketDataDenied("Login failed")
            data = parsed["data"]
            return dict(user_id=_credential(data["user_id"]), access_token=_credential(data["access_token"]))
        finally:
            conn.close()


def _connect(key, token):
    # Optional websocket-client dependency, loaded only after owner approval.
    import websocket
    if websocket.isEnabledForTrace():
        raise MarketDataDenied("Disable socket tracing")
    url = "wss://ws.kite.trade/?" + urlencode(dict(api_key=_credential(key),
                                                  access_token=_credential(token)))
    ws = websocket.create_connection(url, timeout=5, redirect_limit=0, suppress_origin=True)
    if ws.getstatus() != 101:
        ws.close()
        raise MarketDataDenied("Unexpected socket response")
    return ws


class OwnerPairProbe:
    """Bind an owner-authenticated server session to exactly one pending login.

    Serve begin and finish behind the same owner-only session. Pass the original
    callback parameter pairs, including duplicates. Do not expose secrets to a UI.
    Closing the local session does not revoke a remote account session.
    """

    def __init__(self, key, owner, expected_user, keys):
        self._login = OwnerLogin(key, owner)
        self._user = _credential(expected_user)
        self._keys = tuple(keys)
        if len(self._keys) != 2 or len(set(self._keys)) != 2:
            raise MarketDataDenied("Expected two distinct contracts")
        self._lock = Lock()
        self._pending = False

    def begin(self, *, authorized=False):
        with self._lock:
            if authorized is not True or self._pending:
                raise MarketDataDenied("Explicit owner grant required")
            url = self._login.begin()
            self._pending = True
            return url

    def finish(self, owner, pairs, *, secret, authorized=False):
        with self._lock:
            if authorized is not True or not self._pending:
                raise MarketDataDenied("No authorized check")
            self._pending = False
            session = DataSession(self._login.key)
            try:
                session.activate(self._login, owner, pairs, sdk=_Exchange(self._login.key),
                                 secret=secret, expected_user=self._user, authorized=True)
                return probe_pair(session, self._keys, _connect, authorized=True)
            except Exception:
                raise MarketDataDenied("Owner data check failed") from None
            finally:
                session.close()
