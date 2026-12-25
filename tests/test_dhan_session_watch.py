import io
import json
import os
import sqlite3
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch, Mock

from nexus_titan.operations import dhan_session_watch as w
from nexus_titan.operations import dhan_strategy as s
from test_dhan_monitor import at, baseline, stream, MASTER


def sample(i, rising=("NIFTY_CE",), base=10000, second=None):
    t = at(i*2 if second is None else second).isoformat()
    rows = {}
    for j, leg in enumerate(s.book.LEGS):
        px = base+(i*30 if leg in rising else 0)
        rows[leg] = dict(token=101+j, lot=10, bid=px, ask=px+10, volume=100+i,
                         buy_qty=40 if leg in rising else 20, sell_qty=20,
                         expiry="2026-12-29", strike="24000", traded=t)
    return dict(received=t, rows=rows)


class Rules(TestCase):
    def setUp(self):
        self.sim = s.Simulation()

    def start(self, count=4, **kw):
        return [self.sim.step(sample(i, **kw)) for i in range(1, count+1)]

    def test_causal(self):
        rows = self.start()
        self.assertEqual([r["action"] for r in rows], ["WAIT", "WAIT", "CANDIDATE", "ENTRY"])
        self.assertEqual(rows[-1]["fill"]["price"], 10135)
        self.assertEqual(rows[-1]["scores"]["premium"], dict(calls=1, higher=1))

    def test_net(self):
        rows = self.start(8)
        self.assertEqual(rows[-1]["action"], "EXIT")
        self.assertEqual(rows[-1]["net"], 1000-rows[-1]["fees"])
        self.assertEqual(rows[-1]["cash"], s.INITIAL+rows[-1]["net"])
        self.assertIsNone(rows[-1]["position"])
        self.assertEqual(self.sim.step(sample(9))["action"], "ENTRY_LOCKED")

    def test_competing(self):
        self.assertEqual(self.start(5, rising=s.book.LEGS)[-1]["action"], "WAIT")

    def test_depth_veto(self):
        self.start(2)
        snap = sample(3)
        snap["rows"]["NIFTY_CE"]["buy_qty"] = 20
        self.assertEqual(self.sim.step(snap)["action"], "WAIT")

    def test_spread_veto(self):
        self.start(3)
        snap = sample(4)
        snap["rows"]["NIFTY_CE"]["ask"] += 100
        self.assertEqual(self.sim.step(snap)["action"], "VETO_QUOTE")

    def test_debit_cap(self):
        with patch.object(s, "MAX_DEBIT", 1):
            self.assertEqual(self.start()[-1]["action"], "VETO_RISK")

    def test_skip_after_gap(self):
        self.start(3)
        self.sim.pause()
        self.assertEqual(self.sim.step(sample(4))["action"], "WAIT")

    def test_gap_close(self):
        self.start()
        self.sim.pause()
        self.assertIsNone(self.sim.equity)
        self.assertEqual(self.sim.step(sample(9))["action"], "GAP_EXIT")

    def test_loss(self):
        self.start()
        self.assertEqual(self.sim.step(sample(5, (), base=100))["action"], "LOSS_LIMIT")
        self.assertRaises(ValueError, self.sim.step, sample(6))

    def test_early_close(self):
        self.start()
        self.assertEqual(self.sim.step(sample(5, second=19440))["action"], "GAP_EXIT")

    def test_entry_cutoff(self):
        self.assertEqual(self.sim.step(sample(1, second=19200))["action"], "ENTRY_LOCKED")

    def test_duplicate(self):
        self.start(1)
        self.assertRaises(ValueError, self.sim.step, sample(1))

    def test_changed_contract(self):
        self.start(1)
        snap = sample(2)
        snap["rows"]["NIFTY_PE"]["token"] = 999
        self.assertRaises(ValueError, self.sim.step, snap)

    def test_stale(self):
        snap = sample(5)
        snap["rows"]["NIFTY_PE"]["traded"] = at(1).isoformat()
        self.assertRaises(ValueError, self.sim.step, snap)


class JournalTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def fill(self, n=8):
        j = w.Journal(self.root)
        for i in range(1, n+1):
            j.observe(sample(i))
        j.finish(dict(status="HALTED", stage="EMERGENCY", retries=0))

    def test_rebuild(self):
        self.fill()
        self.assertEqual(w.read(self.root, True)["closed"], 1)

    def test_unresolved(self):
        self.fill(4)
        self.assertEqual(w.read(self.root)["action"], "UNRESOLVED")
        self.assertRaises(ValueError, w.read, self.root, True)

    def test_incomplete(self):
        j = w.Journal(self.root)
        j.observe(sample(1))
        j.db.close()
        self.assertRaises(ValueError, w.read, self.root, True)

    def test_corrupt(self):
        self.fill()
        db = sqlite3.connect(self.root/"events.sqlite")
        with db:
            db.execute("DELETE FROM events WHERE seq=3")
        db.close()
        self.assertRaises(ValueError, w.read, self.root, True)

    def test_cash_mutation(self):
        self.fill()
        db = sqlite3.connect(self.root/"events.sqlite")
        with db:
            row = json.loads(db.execute("SELECT report FROM events WHERE seq=5").fetchone()[0])
            row["cash"] += 1
            db.execute("UPDATE events SET report=? WHERE seq=5", (w.encode(row),))
        db.close()
        self.assertRaises(ValueError, w.read, self.root, True)

    def test_stop_before_profile(self):
        (self.root/"STOP").touch()
        with patch.object(w.m.feed, "_read") as request:
            w.worker(self.root,"123","hidden.fixture",{},clock=lambda: at(0))
        request.assert_not_called()
        self.assertEqual(w.read(self.root)["stage"], "EMERGENCY")

    def test_pause_replay(self):
        j = w.Journal(self.root)
        for i in range(1, 5):
            j.observe(sample(i))
        j.publish({"stage":"STALE_GAP"})
        j.observe(sample(9))
        j.finish(dict(status="STOPPED", stage="SESSION_END", retries=1))
        self.assertEqual(w.read(self.root,True)["closed"], 1)

    def test_preopen(self):
        stamps = iter([at(-3599), at(-3598), at(-2699), at(-2699)])
        pauses = []
        with patch.object(w.m.feed, "_read", side_effect=ValueError("hidden.fixture")):
            w.worker(self.root,"123","hidden.fixture",dict(NIFTY=24000,BANKNIFTY=63000),
                     clock=lambda: next(stamps),pause=pauses.append)
        self.assertEqual(pauses,[1])
        self.assertEqual(w.read(self.root)["stage"], "PROFILE")
        self.assertNotIn(b"hidden.fixture", (self.root/"events.sqlite").read_bytes())

    def test_feed(self):
        profile = dict(dhanClientId="123", tokenValidity="22/12/2026 09:00",
                       dataPlan="Active", dataValidity="2027-01-01")
        ws = Mock()
        items = iter(stream(0)+stream(4)+[KeyboardInterrupt()])
        self.time = 0

        def recv():
            item = next(items)
            if isinstance(item, BaseException):
                raise item
            self.time = int.from_bytes(item[22:26], "little")-100
            return item

        ws.recv.side_effect = recv
        with patch.object(w.m.feed,"_read",side_effect=[profile, MASTER, baseline(0)]), patch.object(
                w.m.feed,"_socket",return_value=ws):
            w.worker(self.root,"123","hidden.fixture",dict(NIFTY=24000,BANKNIFTY=63000),clock=lambda: at(self.time))
        ws.close.assert_called_once()
        report = w.read(self.root,True)
        self.assertEqual(report["samples"],4)
        self.assertEqual(report["closed"],0)
        self.assertEqual(report["broker_orders_transmitted"],0)

    def test_worker_lifecycle(self):
        def fake_worker(directory, *args):
            j = w.Journal(directory)
            j.observe(sample(1))
            j.observe(sample(2))
            for _ in range(100):
                if (directory/"STOP").exists():
                    break
                w.sleep(0.05)
            j.finish(dict(status="HALTED",stage="EMERGENCY",retries=0))
        with patch.object(w, "worker", fake_worker), patch.object(w,"now",return_value=at(4)), \
                patch.object(w.sys, "stdin", Mock()), redirect_stdout(io.StringIO()) as output, \
                patch("builtins.input",side_effect=["SIM","24000","63000"]), \
                patch.object(w.getpass,"getpass",side_effect=["123","hidden.fixture"]), \
                patch.object(output,"isatty",return_value=True), patch.object(w.os,"fork", wraps=os.fork) as fork:
            w.launch(self.root)
            self.assertTrue(w.active(self.root))
            self.assertRaises(BlockingIOError, w.launch, self.root)
            (w.current(self.root)/"STOP").touch()
            for _ in range(50):
                if not w.active(self.root):
                    break
                w.sleep(.05)
            self.assertFalse(w.active(self.root))
            self.assertEqual(w.read(w.current(self.root),True)["samples"], 2)
            self.assertRaises(ValueError,w.launch,self.root)
