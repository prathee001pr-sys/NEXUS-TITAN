from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch
import test_dhan_monitor as rig
from nexus_titan.operations import dhan_guard as g


class Safety(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.case = rig.Monitor("test_cash")
        self.case.setUp()
        self.case.windows = [rig.stream(0), rig.stream(10)]
        self.case.quotes = [rig.baseline(0), rig.baseline(10)]
        self.guard = g.Guard(self.root, "DRILL", self.advance)

    def advance(self, n):
        self.case.clock += n

    def drill(self):
        with redirect_stdout(io.StringIO()):
            self.guard.start()
            r = self.case.simulate(guard=self.guard)
            self.guard.finish(r)
        return r

    def test_reconnect_and_latch(self):
        r = self.drill()
        self.assertEqual(self.guard.events, g.EXPECTED)
        self.assertEqual(r["stage"], "EMERGENCY")
        self.assertEqual(r["cycles"][0]["first"]["received"], rig.at(12).isoformat())
        self.assertEqual(g.recover(self.root)["fills"], 8)
        self.assertEqual(g.recover(self.root)["open_units"], 0)
        self.assertNotIn("hidden.fixture", self.guard.path.read_text())

    def test_real_restart(self):
        self.drill()
        src = Path(g.__file__).resolve().parents[2]
        result = subprocess.run([sys.executable, "-IBS", "-c",
            "import sys;sys.path.insert(0,sys.argv.pop(1));from nexus_titan.operations.dhan_guard import main;sys.exit(main())",
            str(src), "--verify"], cwd=self.root, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("RESTART AUDIT PASS", result.stdout)

    def test_latched_before_profile(self):
        g.request_stop(self.root)
        out = self.case.simulate(guard=self.guard)
        self.assertEqual(out["stage"], "EMERGENCY")
        self.case.request.assert_not_called()

    def test_manual_interrupt_during_hold(self):
        self.guard.pause = lambda n: g.request_stop(self.root)
        self.assertEqual(self.drill()["stage"], "EMERGENCY")
        self.assertRaises(ValueError, g.recover, self.root)
        self.assertEqual(len(self.case.sockets), 1)

    def test_no_gap_no_pass(self):
        self.guard.pause = lambda n: None
        self.assertEqual(self.drill()["status"], "BLOCKED")
        self.assertRaises(ValueError, g.recover, self.root)

    def test_resume_prevented(self):
        self.drill()
        self.assertRaises(g.m.EmergencyStop, g.Guard(self.root,"WATCH").start)

    def test_incomplete_start_locked(self):
        with redirect_stdout(io.StringIO()):
            self.guard.start()
        self.assertRaises(ValueError, g.recover, self.root)
        self.assertTrue((self.root/"STOP").exists())
        self.assertRaises(ValueError, g.recover, self.root)

    def test_tamper(self):
        self.drill()
        for path, value in [(("events",), []), (("probe",), []), (("finalized",), False),
                            (("report","broker_orders_transmitted"), 1),
                            (("report","audit","cash"), 2),
                            (("report","cycles",0,"fills",0,"units"), 1),
                            (("report","live_trading_authorized"), True)]:
            doc = json.loads(json.dumps(self.guard.last))
            node = doc
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            g.m.save(self.guard.path, doc)
            self.assertRaises(ValueError, g.recover, self.root)

    def test_loss_boundary(self):
        self.assertEqual(g.loss_probe(), [False, True, True])

    def test_actual_limit_preempts_drill(self):
        with patch.object(g.m, "LOSS_LIMIT", 1):
            r = self.drill()
            self.assertEqual(r["stage"], "LOSS_LIMIT")
            self.assertFalse(self.guard.probe)
            self.assertRaises(ValueError, g.recover, self.root)

    def test_wrong_mode(self):
        self.assertRaises(ValueError, g.Guard, self.root, "LIVE")

    def test_watch_stop(self):
        self.guard = g.Guard(self.root, "WATCH")
        self.case.windows[0][8] = KeyboardInterrupt()
        with redirect_stdout(io.StringIO()):
            self.guard.start()
            result = self.case.simulate(watch=True, guard=self.guard)
            self.guard.finish(result)
        self.assertEqual(result["stage"], "MANUAL")
        self.assertTrue((self.root/"STOP").exists())
        self.assertRaises(ValueError, g.recover, self.root)

    def test_trace_must_prove_gap(self):
        self.drill()
        doc = self.guard.last
        doc["trace"][1]["as_of"] = doc["trace"][4]["as_of"]
        g.m.save(self.guard.path, doc)
        self.assertRaises(ValueError, g.recover, self.root)

    def test_repeated_stop_idempotent(self):
        self.drill()
        for _ in range(3):
            g.request_stop(self.root)
        self.assertEqual(g.recover(self.root)["fills"], 8)

    def test_status_does_not_connect(self):
        self.drill()
        with patch.object(sys, "argv", ["guard", "--status"]), patch.object(g.m.feed, "_read") as request:
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(g.session(self.root), 0)
            self.assertIn("EMERGENCY", output.getvalue())
            request.assert_not_called()

    def test_storage_error_blocks_resume(self):
        with patch.object(g.m, "save", side_effect=OSError("fixture")):
            self.assertRaises(OSError, self.guard.start)
        self.case.assertFalse(self.case.sockets)
