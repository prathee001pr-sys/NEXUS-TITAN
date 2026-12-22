from datetime import date
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from nexus_titan.data import dhan_recovery as r
from test_dhan_readonly import CSV, START, at, packet, quotes

BANK = CSV.replace(b"NIFTY", b"BANKNIFTY").replace(b"24000", b"63000").replace(
    b"101,", b"201,").replace(b"102,", b"202,")
MASTER = CSV + BANK.split(b"\n", 1)[1]


def rest(n, base=100):
    rows = quotes()
    data = rows["data"]["NSE_FNO"]
    for i in (1, 2):
        item = data.pop(str(100+i))
        item.update(last_trade_time=at(n).strftime("%Y-%m-%d %H:%M:%S"), volume=100+n)
        data[str(base+i)] = item
    return rows


def frames(n, base=100):
    return [packet(base+i, n+t) for t in (1, 2) for i in (1, 2)]


class Discovery(TestCase):
    def select(self, raw=MASTER, symbol="NIFTY", spot=24001):
        return r.nearest(raw, START.date(), symbol, spot)

    def test_nifty(self):
        self.assertEqual(self.select().ids, (101, 102))

    def test_bank(self):
        self.assertEqual(self.select(symbol="BANKNIFTY", spot=62990).ids, (201, 202))

    def test_wrong_reference(self):
        self.assertRaises(ValueError, self.select, spot=63000)

    def test_expired(self):
        self.assertRaises(ValueError, self.select, CSV.replace(b"2026-12-29", b"2026-12-15"))

    def test_duplicate(self):
        self.assertRaises(ValueError, self.select, CSV + CSV.split(b"\n", 1)[1])

    def test_earliest(self):
        early = CSV.split(b"\n", 1)[1].replace(b"2026-12-29", b"2026-12-22")
        self.assertEqual(self.select(CSV+early).expiry, date(2026, 12, 22))

    def test_missing_pe(self):
        self.assertRaises(ValueError, self.select, CSV.rsplit(b"\n", 2)[0])


class Observation(TestCase):
    def setUp(self):
        self.profile = dict(dhanClientId="123", tokenValidity="22/12/2026 09:00",
                            dataPlan="Active", dataValidity="2027-01-01")
        self.windows = [frames(0), frames(4)]
        self.responses = [rest(0), rest(4)]
        self.stamps = [2, 2, 6]
        self.ref = {"NIFTY": 24000}
        self.sockets = []
        self.t = 2

    def observe(self, auth=True):
        def read(route, *args):
            if route == "master":
                return MASTER
            if route == "profile":
                return self.profile
            self.t = self.stamps.pop(0)
            return self.responses.pop(0)

        def connect(*args):
            ws = Mock()
            ws.recv.side_effect = self.windows.pop(0)
            self.sockets.append(ws)
            return ws

        with patch.object(r.feed, "_read", side_effect=read) as request, \
             patch.object(r.feed, "_socket", side_effect=connect):
            self.request = request
            result = r.observe("123", "private.fixture", self.ref, authorized=auth,
                               clock=lambda: at(self.t), pause=lambda n: None)
        for ws in self.sockets:
            ws.close.assert_called_once()
        self.assertFalse(any(result[k] for k in result if k.endswith("_authorized")))
        self.assertEqual(result["broker_orders_transmitted"], 0)
        self.assertNotIn("private", json.dumps(result))
        return result

    def test_both(self):
        self.stamps = [2, 6, 10, 14]
        self.ref["BANKNIFTY"] = 63000
        self.responses += [rest(8, 200), rest(12, 200)]
        self.windows += [frames(8, 200), frames(12, 200)]
        out = self.observe()
        self.assertEqual(out["status"], "OBSERVED")
        self.assertEqual([p["updates"] for p in out["pairs"]], [[2, 2], [2, 2]])
        self.assertEqual(len(self.sockets), 4)
        for ws in self.sockets:
            self.assertEqual(json.loads(ws.send.call_args.args[0])["RequestCode"], 21)

    def test_single(self):
        self.stamps = [2, 6]
        self.assertTrue(self.observe()["pairs"][0]["reconnect_verified"])

    def test_retry(self):
        self.windows.insert(0, [TimeoutError()])
        self.responses.insert(0, rest(0))
        self.assertEqual(self.observe()["pairs"][0]["retries"], 1)

    def test_retry_limit(self):
        self.stamps = [2, 6]
        self.windows = [[TimeoutError()], [ConnectionResetError()]]
        self.assertEqual(self.observe()["stage"], "NIFTY_STREAM")
        self.assertEqual(len(self.sockets), 2)

    def test_no_consent(self):
        self.assertEqual(self.observe(1)["stage"], "CONSENT")
        self.request.assert_not_called()

    def test_invalid_symbol(self):
        self.ref = {"bad": 1234}
        self.assertEqual(self.observe()["stage"], "INPUT")
        self.request.assert_not_called()

    def test_market_closed(self):
        self.t = 20000
        self.assertEqual(self.observe()["stage"], "MARKET_WINDOW")
        self.request.assert_not_called()

    def test_inactive(self):
        self.profile["dataPlan"] = "Inactive"
        self.assertEqual(self.observe()["stage"], "PROFILE")
        self.assertFalse(self.sockets)

    def test_stale(self):
        self.stamps = [8]
        self.assertEqual(self.observe()["stage"], "NIFTY_REST")

    def test_regressed_baseline(self):
        self.responses[1] = rest(1)
        self.assertEqual(self.observe()["stage"], "NIFTY_REST")

    def test_no_reuse(self):
        self.stamps = [2, 6]
        self.windows[1] = frames(0)
        self.assertEqual(self.observe()["stage"], "NIFTY_RECONNECT")

    def test_duplicate(self):
        self.windows[0] = frames(0)[:2]*1024
        self.assertEqual(self.observe()["stage"], "NIFTY_STREAM")

    def test_missing_leg(self):
        self.windows[0] = [packet(101, 1), packet(101, 2), ValueError("private.fixture")]
        self.assertEqual(self.observe()["status"], "BLOCKED")

    def test_wrong_token(self):
        self.windows[0] = [packet(201, 1)]
        self.assertEqual(self.observe()["stage"], "NIFTY_STREAM")

    def test_reconnect_timeout(self):
        self.stamps = [2, 155]
        self.assertEqual(self.observe()["status"], "BLOCKED")

    def test_redacted(self):
        self.windows[0] = [ValueError("private.fixture")]
        self.assertEqual(self.observe()["pairs"], [])
