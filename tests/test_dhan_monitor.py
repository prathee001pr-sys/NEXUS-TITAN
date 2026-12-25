import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
from nexus_titan.operations import dhan_monitor as m
from test_dhan_recovery import MASTER, rest, frames, packet, at


def baseline(n):
    raw = rest(n)
    raw["data"]["NSE_FNO"].update(rest(n, 200)["data"]["NSE_FNO"])
    return raw


def stream(n):
    return [packet(key, t) for t in range(n+1, n+5) for key in (101, 102, 201, 202)]


class Monitor(TestCase):
    def setUp(self):
        self.windows = [stream(0), stream(6)]
        self.refs = {"NIFTY": 24000, "BANKNIFTY": 63000}
        self.profile = dict(dhanClientId="123", tokenValidity="22/12/2026 09:00",
                            dataPlan="Active", dataValidity="2027-01-01")
        self.clock = 0
        self.quotes = [baseline(0), baseline(6)]
        self.events = []
        self.sockets = []

    def simulate(self, consent=True, watch=False, guard=None):
        def read(route, *args):
            if route == "profile":
                return self.profile
            if route == "master":
                return MASTER
            self.assertEqual(route, "quote")
            self.assertEqual(args[2], (101, 102, 201, 202))
            return self.quotes.pop(0)

        def connect(*args):
            ws = Mock()
            packets = iter(self.windows.pop(0))
            self.sockets.append(ws)

            def receive():
                item = next(packets)
                if isinstance(item, BaseException):
                    raise item
                self.clock = max(self.clock, int.from_bytes(item[22:26], "little")-100)
                return item
            ws.recv.side_effect = receive
            return ws

        def pause(delta):
            self.clock += delta

        with patch.object(m.feed, "_read", side_effect=read) as request, patch.object(
                m.feed, "_socket", side_effect=connect):
            result = m.run("123", "hidden.fixture", self.refs, consent=consent, watch=watch,
                           clock=lambda: at(self.clock), pause=pause, publish=guard.publish if guard else self.events.append, guard=guard)
            self.request = request
        for ws in self.sockets:
            ws.close.assert_called_once()
            self.assertEqual(json.loads(ws.send.call_args.args[0])["InstrumentCount"], 4)
        self.assertNotIn("hidden.fixture", json.dumps([result, self.events]))
        self.assertEqual(result["broker_orders_transmitted"], 0)
        return result

    def test_cash(self):
        r = self.simulate()
        self.assertEqual(r["status"], "RECONCILED", r["stage"])
        self.assertEqual(r["audit"]["fills"], 16)
        self.assertEqual(r["audit"]["open_units"], 0)
        self.assertEqual(r["connections"], 2)
        for cycle in r["cycles"]:
            self.assertEqual(cycle["gross"], -400)
            self.assertEqual(cycle["slippage"], 400)
            self.assertGreater(cycle["fees"], 16000)
            self.assertEqual(cycle["net"], -800-cycle["fees"])

    def test_no_consent(self):
        self.assertEqual(self.simulate(1)["stage"], "CONSENT")
        self.request.assert_not_called()

    def test_bad_profile(self):
        self.profile["dataPlan"] = "Inactive"
        self.assertEqual(self.simulate()["stage"], "PROFILE")
        self.assertFalse(self.sockets)

    def test_missing_contract(self):
        del self.quotes[0]["data"]["NSE_FNO"]["201"]
        self.assertEqual(self.simulate()["stage"], "REST")
        self.assertFalse(self.sockets)

    def test_partial_cancel(self):
        self.windows[0] = stream(0)[:8]+[KeyboardInterrupt()]
        out = self.simulate()
        self.assertEqual(out["stage"], "MANUAL")
        self.assertFalse(out["cycles"])

    def test_timeout_discards_entry(self):
        self.windows = [stream(0)[:8]+[TimeoutError()], stream(4), stream(10)]
        self.quotes = [baseline(0), baseline(4), baseline(10)]
        r = self.simulate()
        self.assertEqual(r["status"], "RECONCILED")
        self.assertEqual(r["retries"], 1)
        self.assertEqual(r["cycles"][0]["first"]["received"], at(6).isoformat())
        self.assertIn("PAUSED", [s["status"] for s in self.events])

    def test_retry_limit(self):
        self.windows = [[TimeoutError()] for _ in range(3)]
        self.quotes = [baseline(n) for n in (0, 2, 4)]
        r = self.simulate()
        self.assertEqual(r["status"], "BLOCKED")
        self.assertEqual(r["retries"], 2)

    def test_high_water(self):
        self.windows[0] = stream(0)[:8]+[ConnectionResetError()]
        self.quotes[1] = baseline(1)
        self.assertEqual(self.simulate()["stage"], "REST")

    def test_foreign_packet(self):
        self.windows[0] = [packet(400, 1)]
        self.assertEqual(self.simulate()["stage"], "FRAME")

    def test_insufficient_size(self):
        self.windows[0] = [packet(101, 1, qty=1)]
        self.assertEqual(self.simulate()["reason"], "INSUFFICIENT_SIZE")

    def test_gap(self):
        self.windows[0] = [packet(101, 6)]
        self.simulate()
        self.assertEqual(self.events[0]["stage"], "STALE_GAP")

    def test_loss_halts(self):
        with patch.object(m, "LOSS_LIMIT", 1):
            r = self.simulate()
        self.assertEqual(r["stage"], "LOSS_LIMIT")
        self.assertEqual(len(self.sockets), 1)

    def test_cash_shortfall(self):
        with patch.object(m, "INITIAL", 100):
            r = self.simulate()
        self.assertEqual(r["stage"], "REPLAY")
        self.assertFalse(r["cycles"])

    def test_watch_stays_connected(self):
        self.windows[1].extend(stream(10)+[KeyboardInterrupt()])
        out = self.simulate(watch=True)
        self.assertEqual(out["samples"], 6)
        self.assertEqual(out["connections"], 2)
        self.assertEqual(out["stage"], "MANUAL")
        self.assertEqual(len(out["cycles"]), 2)

    def test_disk_replay(self):
        r = self.simulate()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"test.json"
            m.save(path, r)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(m.verify(path), r["audit"])
            r["cycles"][0]["fills"][3]["price"] += 1
            m.save(path, r)
            self.assertRaises(ValueError, m.verify, path)

    def test_duplicate_cycle(self):
        r = self.simulate()
        self.assertRaises(ValueError, m.book.audit, [r["cycles"][0]]*2, m.INITIAL, m.LOSS_LIMIT)

    def test_exit_trade_before_entry_receipt(self):
        c = self.simulate()["cycles"][0]
        c["first"]["received"] = at(4).isoformat()
        c["last"]["received"] = at(5).isoformat()
        self.assertRaises(ValueError, m.book.replay, c["first"], c["last"], m.INITIAL)

    def test_clock_reversal(self):
        with patch.object(m.feed, "_read", side_effect=[self.profile, MASTER]):
            result = m.run("123", "hidden.fixture", self.refs, consent=True, clock=iter([at(3), at(2)]).__next__)
        self.assertEqual(result["stage"], "CLOCK_INVALID")

    def test_expired_contract(self):
        c = self.simulate()["cycles"][0]
        c["first"]["rows"]["NIFTY_CE"]["expiry"] = "2025-12-20"
        self.assertRaises(ValueError, m.book.validate, c["first"])

    def test_report_order_flag_denied(self):
        r = self.simulate()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"test.json"
            for key in ("live_trading_authorized", "paper_order_authorized", "strategy_promotion_authorized"):
                m.save(path, dict(r, **{key: True}))
                self.assertRaises(ValueError, m.verify, path)

    def test_watch_deadline(self):
        self.windows[1].append(packet(101, 1800))
        r = self.simulate(watch=True)
        self.assertEqual((r["status"], r["stage"]), ("STOPPED", "SESSION_END"))

    def test_watch_token_expiry(self):
        self.profile["tokenValidity"] = "21/12/2026 10:01"
        self.windows[1].append(packet(101, 60))
        r = self.simulate(watch=True)
        self.assertEqual((r["status"], r["stage"]), ("BLOCKED", "SESSION_EXPIRED"))

    def test_changed_cost_setting(self):
        r = self.simulate()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"test.json"
            m.save(path, dict(r, slippage_paise_per_unit=0))
            self.assertRaises(ValueError, m.verify, path)

    def test_insufficient_updates(self):
        self.windows[0] = [packet(101, 1)]*8192
        self.simulate()
        self.assertEqual(self.events[0]["status"], "PAUSED")
