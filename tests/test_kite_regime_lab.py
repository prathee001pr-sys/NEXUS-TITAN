from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from nexus_titan.operations import kite_regime_lab as lab
from nexus_titan.operations.kite_chain_review import review_chain, _regime


class Regimes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.examples = {i:lab.trial(i) for i in range(0,16,2)}

    def test_boundaries(self):
        self.assertEqual(_regime([100,101,102]),"WARMUP")
        self.assertEqual(_regime([100,102]),"SHOCK")
        self.assertEqual(_regime([100,100,100,100]),"RANGE")
        self.assertEqual(_regime([98,99,100,101]),"UP")
        self.assertEqual(_regime([101,100,99,98]),"DOWN")

    def test_vertical_selection(self):
        for i, shape in [(0,"bull_call"),(2,"bear_put")]:
            self.assertEqual(self.examples[i]["labels"][0]["shape"],shape)
            self.assertEqual(self.examples[i]["events"].count("CLOSED"),2)

    def test_range_abstention(self):
        r = self.examples[4]
        self.assertTrue(r["results"]["baseline"]["closed"])
        self.assertFalse(r["results"]["filtered"]["closed"])

    def test_late_shock(self):
        self.assertEqual(self.examples[6]["events"],["REGIME_VETO"])

    def test_reversal(self):
        self.assertEqual(self.examples[8]["events"],["REGIME_VETO"])

    def test_risk_not_overridden(self):
        self.assertIn("LIQUIDITY_VETO",self.examples[10]["events"])
        master, frames, _ = lab.fixture(0)
        r = review_chain(master,frames,capital=100,close_from=6,regime_filter=True)
        self.assertFalse(r["body"]["portfolio"]["closed"])

    def test_disagreement(self):
        self.assertEqual(self.examples[12]["labels"][0]["status"],"HOLD")

    def test_retry_exit(self):
        self.assertEqual(self.examples[14]["events"][-3:],["NO_FILL","CLOSED","CLOSED"])

    def test_causal_regime(self):
        m,frames,_ = lab.fixture(0)
        opts = dict(capital=100000,regime_filter=True)
        short = review_chain(m,frames[:4],**opts)
        long = review_chain(m,frames,**opts)
        self.assertEqual(short["body"]["history"],long["body"]["history"][:4])

    def test_invalid_filter(self):
        m,frames,_ = lab.fixture(0)
        with self.assertRaises(ValueError):
            review_chain(m,frames,capital=100000,regime_filter="yes")

    def test_holdout_never_changes_fit(self):
        a = self.examples[0]
        b = lab.trial(48)
        flipped = deepcopy(b)
        for label in flipped["labels"]:
            label["outcome"] = "SELL" if label["outcome"]=="BUY" else "BUY"
        x,y = [lab.score([a,r])["spot"] for r in (b,flipped)]
        self.assertEqual(x["rates"],y["rates"])
        self.assertNotEqual(x["brier"],y["brier"])
        self.assertAlmostEqual(x["brier"],1/16)
        self.assertAlmostEqual(x["ece"],.25)

    def test_no_synthetic_authority(self):
        s = lab.summary(list(self.examples.values()),"test")
        self.assertIsNone(s["agents"]["spot"]["brier"])
        for k in ("independent_market_evidence","broker_orders_transmitted","live_trading_authorized",
                  "paper_order_authorized","strategy_promotion_authorized","weight_change_authorized"):
            self.assertFalse(s[k])


class Recovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)/"live"
        self.copy = Path(temp.name)/"new"
        lab.initialize(self.root)

    def start(self):
        lab.command(self.root,"resume")
        return lab.command(self.root,"step",1)

    def test_default_pause(self):
        self.assertEqual(lab.command(self.root,"step")["completed"],0)

    def test_invalid_switch(self):
        (self.root/"control.json").write_text("true")
        self.assertFalse(lab.command(self.root,"step")["running"])

    def test_missing_switch(self):
        (self.root/"control.json").unlink()
        with self.assertRaises(FileNotFoundError):
            lab.command(self.root,"step")

    def test_pause_before_commit(self):
        original = lab.trial
        def interrupt(i):
            lab.write(self.root/"control.json","PAUSED")
            return original(i)
        lab.command(self.root,"resume")
        with patch.object(lab,"trial",side_effect=interrupt):
            self.assertEqual(lab.command(self.root,"step")["completed"],0)

    def test_racing_writers(self):
        lab.command(self.root,"resume")
        with ThreadPoolExecutor(2) as pool:
            sessions = list(pool.map(lambda _:lab.command(self.root,"step",1)["completed"],range(2)))
        self.assertEqual(sorted(sessions),[1,2])

    def test_restore_requires_new_path(self):
        s = self.start()
        with self.assertRaises(FileExistsError):
            lab.restore(self.root/"backup.json",self.root,s["tip"])

    def test_restored_paused(self):
        s = self.start()
        lab.restore(self.root/"backup.json",self.copy,s["tip"])
        self.assertEqual(lab.command(self.copy,"step"),dict(s,running=False))
        lab.command(self.copy,"resume")
        self.assertEqual(lab.command(self.copy,"step",1)["completed"],2)

    def test_wrong_tip(self):
        self.start()
        with self.assertRaises(ValueError):
            lab.restore(self.root/"backup.json",self.copy,"invalid")
        self.assertFalse(self.copy.exists())

    def test_tampered_record(self):
        self.start()
        with closing(sqlite3.connect(self.root/"lab.sqlite")) as db, db:
            db.execute("UPDATE learnings SET evidence='bad'")
        with self.assertRaises(ValueError):
            lab.command(self.root,"step")

    def test_missing_row(self):
        self.start()
        with closing(sqlite3.connect(self.root/"lab.sqlite")) as db, db:
            db.execute("DELETE FROM learnings")
        with self.assertRaises(ValueError):
            lab.command(self.root,"step")

    def test_crash_after_commit(self):
        old = (self.root/"latest.json").read_bytes()
        first = self.start()
        (self.root/"latest.json").write_bytes(old)
        (self.root/"backup.json").unlink()
        self.assertEqual(first,lab.command(self.root,"status"))
        self.assertEqual(len(json.loads((self.root/"backup.json").read_text())),1)

    def test_batch_cap(self):
        for size in (True,0,13):
            with self.assertRaises(ValueError):
                lab.command(self.root,"step",size)
