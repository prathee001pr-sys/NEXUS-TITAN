from collections import deque
from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import fcntl

from nexus_titan.operations import dhan_capital385 as x, dhan_evidence347 as fixture
from test_dhan_session_watch import sample
from test_dhan_sensitivity375 import prepare

LEG="NIFTY_CE"
def tick(acc,h,i,bid=None,second=None):
    snap=sample(i,second=second)
    if bid is not None:snap["rows"][LEG].update(bid=bid,ask=bid+10)
    now=datetime.fromisoformat(snap["received"])
    acc.step(now,snap,{k:{"candidate":k==LEG} for k in x.s.book.LEGS},h,i)
    h.append((now,snap))
    return snap

class Protection(TestCase):
    def test_cost_and_stress(self):
        snaps,h=prepare();q=snaps[-1]["rows"][LEG]
        debit,loss=x.entry_estimate(q,0)
        stressed_debit,stressed_loss=x.entry_estimate(q,5)
        self.assertGreater(stressed_debit,debit);self.assertGreater(stressed_loss,loss)
        self.assertGreater(loss,0)
    def test_freshness_and_warmup(self):
        snaps,h=prepare(count=4);now=datetime.fromisoformat(snaps[-1]["received"])
        self.assertFalse(x.fresh(h,now,snaps[-1],LEG))
        snaps,h=prepare();now=datetime.fromisoformat(snaps[-1]["received"])
        self.assertTrue(x.fresh(h,now,snaps[-1],LEG))
        snaps[-1]["rows"][LEG]["traded"]=(now-timedelta(seconds=4)).isoformat()
        self.assertFalse(x.fresh(h,now,snaps[-1],LEG))
    def test_gap_denied(self):
        snaps,h=prepare()
        self.assertFalse(x.fresh(h,datetime.fromisoformat(snaps[-1]["received"])+timedelta(seconds=10),snaps[-1],LEG))
    def test_debit_veto(self):
        acc=x.Capital("risk_only385");h=deque()
        for i in range(1,8):tick(acc,h,i,bid=60000+i*30)
        self.assertIsNone(acc.position);self.assertGreater(acc.reasons["DEBIT"],0)
    def test_shock_budget_veto(self):
        acc=x.Capital("risk_only385");h=deque()
        acc.gross_loss=x.DESIGN["day_gross_loss_paise"]-100
        for i in range(1,8):tick(acc,h,i)
        self.assertIsNone(acc.position);self.assertGreater(acc.reasons["SHOCK_BUDGET"],0)
    def test_loss_streak_locks_flat(self):
        a=x.Capital("risk_only385");a.streak=2;h=deque()
        for i in range(1,10):tick(a,h,i)
        self.assertEqual(a.lock_reason,"LOSS_STREAK");self.assertIsNone(a.pending)
    def test_gross_losses_not_replenished(self):
        a=x.Capital("risk_only385");a.gross_loss=50000;a.cash+=100000
        tick(a,deque(),1)
        self.assertEqual(a.lock_reason,"GROSS_LOSS")
    def test_drawdown_locks_flat(self):
        a=x.Capital("risk_only385");a.dd=50000
        tick(a,deque(),1)
        self.assertEqual(a.lock_reason,"DRAWDOWN")
    def test_noncausal_stop_not_used_and_overshoot_visible(self):
        a=x.Capital("risk_only385");h=deque()
        for i in range(1,7):tick(a,h,i)
        self.assertIsNotNone(a.position)
        tick(a,h,7,bid=7000)
        self.assertIsNotNone(a.position);self.assertEqual(a.path.trigger,"CAPITAL_MARK")
        tick(a,h,8,bid=5000)
        self.assertIsNone(a.position);self.assertEqual(a.paths[-1]["reason"],"CAPITAL_MARK")
        self.assertEqual(a.overshoot,1);self.assertGreater(a.gross_loss,x.DESIGN["trade_mark_paise"])
        self.assertIsNotNone(a.lock_reason)
        tick(a,h,9);self.assertIsNone(a.pending)
    def test_gap_exit_actual_quote(self):
        a=x.Capital("risk_only385");h=deque()
        for i in range(1,7):tick(a,h,i)
        a.pause();h.clear()
        tick(a,h,7,bid=7000,second=28)
        self.assertIsNone(a.position);self.assertEqual(a.gap_exits,1)
        self.assertGreater(a.max_loss,x.DESIGN["trade_mark_paise"])
    def test_confirmation_veto(self):
        a=x.Capital("risk_only385");h=deque()
        for i in range(1,6):tick(a,h,i)
        self.assertEqual(a.pending,LEG)
        tick(a,h,6,bid=60000)
        self.assertIsNone(a.position);self.assertIsNone(a.pending);self.assertEqual(a.reasons["DEBIT"],1)
    def test_no_conflict_override(self):
        a=x.Capital("risk_only385");snap=sample(5)
        a.step(datetime.fromisoformat(snap["received"]),snap,{k:{"candidate":True} for k in x.s.book.LEGS},deque(),5)
        self.assertIsNone(a.pending)

class Evidence(TestCase):
    def setUp(self):
        t=TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name);(self.root/"owner.lock").touch()
        self.folder=self.root/fixture.BASE.date().isoformat();self.folder.mkdir()
    def make(self,finish=True):
        j=x.w.Journal(self.folder)
        for i in range(1,25):j.observe(fixture.fixture(i))
        if finish:j.finish(dict(status="BLOCKED",stage="RECEIVE",retries=2))
        else:j.db.close()
    def test_readonly_replay_and_feed(self):
        self.make();before=(self.folder/"events.sqlite").read_bytes()
        r=x.report(self.root,True)
        self.assertEqual(r["partial"]["days"],1);self.assertEqual(r["partial"]["feed"]["samples"],24)
        self.assertFalse(r["actual_feed_repaired"]);self.assertFalse(r["loss_free_guaranteed"])
        self.assertEqual(before,(self.folder/"events.sqlite").read_bytes())
        self.assertEqual(r["partial"]["pairs"]["capital_stress385"]["reference"],"reference_stress")
    def test_no_trades_not_proof(self):
        self.make();r=x.report(self.root)
        z=r["partial"]["pairs"]["flat"];self.assertEqual(z["net_paise"],0)
        self.assertEqual(z["closed"],0);self.assertFalse(r["prospective_gate"]["numeric_conditions_met"])
    def test_empty_holdout(self):
        a=x.gate([]);self.assertFalse(a["numeric_conditions_met"]);self.assertFalse(a["promotion"])
        self.assertIn("MIN_COMMON_FULL_DAYS",a["reasons"])
    def test_interrupted_excluded(self):
        self.make(False);self.assertIn(self.folder.name,x.report(self.root)["excluded_days"])
    def test_active_lock(self):
        with (self.root/"owner.lock").open("rb") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):x.report(self.root)
    def test_stress_excluded_dates(self):
        self.make();r=x.read_day(self.folder)
        r["accounts"]["capital_stress385"]["valid"]=False
        z=x.summary([r],"capital_stress385","reference_stress")
        self.assertIsNone(z["net_paise"]);self.assertEqual(z["excluded_dates"],[self.folder.name])
    def test_candidate_no_activation(self):
        self.make();r=x.report(self.root)
        self.assertFalse(r["policy_selected"]);self.assertFalse(r["weights_changed"]);self.assertEqual(r["broker_orders"],0)
