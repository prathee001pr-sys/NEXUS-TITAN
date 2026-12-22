from unittest import TestCase
from unittest.mock import Mock, patch
from tempfile import TemporaryDirectory
from pathlib import Path
import fcntl
from nexus_titan.operations import dhan_pulse as p
from test_dhan_session_watch import sample, at, w, MASTER, baseline


class Pulse(TestCase):
    def setUp(self):
        self.sim = w.Simulation()

    def play(self, n):
        for i in range(1, n+1):
            r = self.sim.step(sample(i))
        return r

    def test_pending(self):
        x = p.project(self.play(3), True, False, at(6))
        self.assertEqual((x["pending"], x["units"]), ("NIFTY_CE", 0))

    def test_boundary(self):
        r = self.play(4)
        x = p.project(r, True, False, at(13))
        self.assertEqual((x["state"], x["scores"]), ("FRESH", [1,1,1,1]))
        self.assertNotIn("token", str(x))
        y = p.project(r, True, False, at(14))
        self.assertIsNone(y["net"])
        self.assertEqual(y["state"], "STALE")

    def test_stop(self):
        r = self.play(4)
        self.assertEqual(p.project(r, True, True, at(9))["state"], "STOP_REQUESTED")
        self.assertEqual(p.project(r, False, False, at(9))["state"], "INTERRUPTED")

    def test_fail_closed(self):
        r = self.play(1)
        for field in ("live_trading_authorized", "broker_orders_transmitted", "strategy_promotion_authorized"):
            self.assertRaises(ValueError, p.project, dict(r, **{field:True}), True, False, at(2))
        self.assertRaises(ValueError, p.project, r, True, False, at(1))

    def test_lock_and_recovery(self):
        with TemporaryDirectory() as d:
            root = Path(d)
            folder = root/at(0).date().isoformat()
            folder.mkdir()
            (root/"latest").write_text(folder.name)
            j = w.Journal(folder)
            with (root/"owner.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                def state():
                    return p.snapshot(root, lambda: at(5))["state"]
                self.assertEqual(state(), "STARTING")
                j.observe(sample(1))
                j.publish(dict(stage="STALE_GAP"))
                self.assertEqual(state(), "PAUSED")
                j.observe(sample(2))
                self.assertEqual(state(), "FRESH")
            self.assertEqual(state(), "INTERRUPTED")
            j.finish(dict(status="BLOCKED", stage="STALE_GAP", retries=1))
            self.assertEqual(state(), "BLOCKED")
            self.assertEqual(w.read(folder, True)["samples"], 2)

    def test_redact(self):
        r = self.play(1)
        x = p.project(dict(r, action="BLOCKED", stage="unknown-private"), False, False, at(3))
        self.assertEqual(x["cause"], "")

    def test_profile_guard(self):
        profile = dict(dhanClientId="123",tokenValidity="21/12/2026 15:30",
                       dataPlan="Active",dataValidity="2027-01-01")
        valid = dict(profile,tokenValidity="21/12/2026 16:30")
        for values,stage,connections in [
                ([profile],"COVERAGE_SHORT",0),
                ([valid, MASTER, baseline(0), dict(valid,dataPlan="Inactive")],"REAUTH",1),
                ([valid, MASTER, baseline(0), profile],"COVERAGE_SHORT",1)]:
            with patch.object(w.m.feed,"_read",side_effect=values), patch.object(w.m.feed,"_socket") as sock:
                sock.return_value.recv.side_effect = TimeoutError()
                r = w.m.run("123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),consent=True,
                            watch=True,clock=lambda:at(0),pause=lambda n:None,guard=Mock(),observer=Mock())
                self.assertEqual((r["stage"],sock.call_count,r["samples"]),(stage,connections,0))
