import fcntl
import sqlite3
import tempfile
from pathlib import Path
from unittest import TestCase
from nexus_titan.operations import dhan_review as review
from test_dhan_session_watch import sample


class OfflineReview(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.day = self.root/sample(1)["received"][:10]
        self.day.mkdir()
        (self.root/"latest").write_text(self.day.name)
        (self.root/"owner.lock").touch()
        self.j = review.watch.Journal(self.day)
        self.addCleanup(self.j.db.close)

    def play(self, n, blocked=False):
        for i in range(1, n+1):
            self.j.observe(sample(i))
        self.finish(blocked)
        return review.review(self.root)

    def finish(self, blocked=False):
        self.j.finish(dict(status="BLOCKED" if blocked else "STOPPED",
                           stage="STALE_GAP" if blocked else "SESSION_END", retries=0))

    def test_one_sample(self):
        r, h = self.play(1, True)
        self.assertEqual((r["samples"], r["net"], h["session_end_with_labels"]), (1, 0, 0))
        self.assertFalse(h["promotion"])
        self.assertNotIn("NIFTY", review.receipt(r))

    def test_idempotent(self):
        r, h = self.play(8)
        self.assertEqual((r, h), review.review(self.root))
        self.assertEqual(h["closed"], 1)
        self.assertEqual(r["scores"]["baseline"], dict(higher=5, calls=20, missed=4))
        self.assertEqual(r["legs"]["NIFTY_CE"]["premium"], dict(higher=5, calls=5, missed=1))
        self.assertEqual(r["scores"]["candidate"], r["scores"]["depth"])
        self.assertGreater(r["drawdown"], 0)

    def test_exclude_partial(self):
        r, h = self.play(8, True)
        self.assertEqual((r["closed"], h["closed"]), (1, 0))

    def test_breaks(self):
        for i in (1, 2, 3):
            self.j.observe(sample(i))
        self.j.publish(dict(stage="RECONNECT"))
        for i in (4, 5, 6, 10):
            self.j.observe(sample(i))
        self.finish()
        r, h = review.review(self.root)
        self.assertEqual(r["scores"]["premium"], dict(calls=0, higher=0, missed=2))
        self.assertEqual(r["pauses"], 1)
        self.assertFalse(r["eligible"])

    def test_lock(self):
        self.play(1)
        with (self.root/"owner.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                review.review(self.root)

    def test_incomplete(self):
        self.j.observe(sample(1))
        with self.assertRaises(ValueError):
            review.review(self.root)

    def test_tamper(self):
        self.play(3)
        db = sqlite3.connect(self.day/"events.sqlite")
        db.execute("UPDATE events SET report='{}' WHERE seq=2")
        db.commit()
        db.close()
        with self.assertRaises(ValueError):
            review.review(self.root)

class TradeAudit(TestCase):
    def run_day(self, gap=False, veto=False, loss=False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)/sample(1)["received"][:10]
            root.mkdir()
            j = review.watch.Journal(root)
            try:
                for i in range(1,9):
                    if gap and i == 5:
                        j.publish(dict(stage="RECONNECT"))
                    j.observe(sample(i, rising=() if veto and i>=4 else ("NIFTY_CE",),
                                     base=9800 if loss and i>=5 else 10000))
                j.finish(dict(status="STOPPED",stage="SESSION_END",retries=0))
                return review.evaluate(root)
            finally:
                j.db.close()

    def test_roundtrip(self):
        r = self.run_day()
        a = r["attribution"]
        t = a["trades"][0]
        self.assertEqual((t["movement"], t["spread"], t["slip"], t["gross"]),(1200,100,100,1000))
        self.assertEqual(t["net"],r["net"])
        self.assertEqual(t["reason"],"HOLD_LIMIT")
        self.assertEqual(a["erased_by_fees"],1)
        self.assertEqual(a["intervals"],7)
        self.assertEqual(a["longest_ms"],2000)

    def test_gap(self):
        self.assertEqual(self.run_day(gap=True)["attribution"]["trades"][0]["reason"],"GAP_EXIT")

    def test_veto(self):
        a = self.run_day(veto=True)["attribution"]
        self.assertEqual(a["vetoes"],{"NIFTY_CE BID_DOWN+SIGNAL_LOST":1})
        self.assertEqual(a["trades"],[])

    def test_negative_before_fees(self):
        a = self.run_day(loss=True)["attribution"]
        self.assertLess(a["totals"]["gross"],0)
        self.assertEqual(a["erased_by_fees"],0)

    def test_mobile(self):
        r = self.run_day()
        line = review.mobile(review.receipt(r),r["attribution"])
        self.assertTrue(line.startswith("T281~T277."))
        self.assertNotIn("NIFTY",line)
        self.assertEqual(len(line.split("~")),4)

    def test_mismatch(self):
        with self.assertRaises(ValueError):
            review.Attribution().finish(dict(closed=0,fees=1,net=0),0)
