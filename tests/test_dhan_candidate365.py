from collections import deque
from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import fcntl
import json
from nexus_titan.operations import dhan_candidate365 as x, dhan_evidence347 as fixture
from test_dhan_session_watch import sample

def quotes(n=24,fast=False,pause_at=None):
    sim=x.s.Simulation();replay=x.Replay()
    for i in range(1,n+1):
        if i==pause_at:
            sim.pause();replay.event(None,sim.summary("PAUSED_RECONNECT"))
        snap=sample(i)
        if fast:
            q=snap["rows"]["NIFTY_CE"]
            q.update(bid=10000+i*300,ask=10010+i*300)
        row=sim.step(snap);replay.event(snap,row)
        if sim.halted:break
    return sim,replay

class Features(TestCase):
    def features(self,fast=False):
        snaps=[sample(i) for i in range(1,5)]
        if fast:
            for i, snap in enumerate(snaps,1):
                q=snap["rows"]["NIFTY_CE"];q.update(bid=10000+i*300,ask=10010+i*300)
        hist=deque((datetime.fromisoformat(q["received"]),q) for q in snaps[:-1])
        return snaps,hist
    def test_small_movement_cost_veto(self):
        snaps,hist=self.features()
        r=x.entry_features(hist,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
        self.assertFalse(r["cost"]);self.assertTrue(r["regime"]);self.assertTrue(r["liquidity"])
    def test_large_movement_passes_only_observed_hurdle(self):
        snaps,hist=self.features(True)
        r=x.entry_features(hist,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
        self.assertTrue(r["cost"]);self.assertGreaterEqual(r["movement_paise"],r["stressed_hurdle_paise"])
    def test_missing_history(self):
        snaps,hist=self.features();hist.popleft()
        self.assertIsNone(x.entry_features(hist,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE"))
    def test_spread_and_depth_persistence(self):
        snaps,hist=self.features(True)
        snaps[-2]["rows"]["NIFTY_CE"]["sell_qty"]=10
        snaps[-1]["rows"]["NIFTY_CE"]["ask"]+=100
        r=x.entry_features(hist,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
        self.assertFalse(r["liquidity"]);self.assertFalse(r["depth"]);self.assertFalse(r["tight"])
    def test_opposite_rise_blocks_regime(self):
        snaps,hist=self.features(True)
        q=snaps[-1]["rows"]["NIFTY_PE"];q["bid"]+=100
        r=x.entry_features(hist,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
        self.assertFalse(r["regime"])
    def test_future_history_denied(self):
        snaps,hist=self.features()
        hist[-1]=(datetime.fromisoformat(snaps[-1]["received"])+timedelta(seconds=1),hist[-1][1])
        with self.assertRaises(ValueError):x.entry_features(hist,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
    def test_missing_reason_not_loss(self):
        self.assertEqual(x.rejected("joint",None),("HISTORY",))
        self.assertEqual(x.rejected("joint",{"unpriceable":True}),("UNPRICEABLE",))

class Portfolio(TestCase):
    def test_reference_matches_and_cost_veto(self):
        sim,replay=quotes()
        a=replay.accounts
        self.assertEqual(a["reference"].cash,sim.cash)
        self.assertEqual(a["cost365"].trades,[])
        self.assertGreater(a["cost365"].rejected,0)
        self.assertGreater(a["cost365"].missing,0)
    def test_next_quote_entry_and_stress(self):
        _,r=quotes(fast=True)
        a=r.accounts
        self.assertTrue(a["joint_adaptive365"].trades)
        self.assertGreaterEqual(a["joint_adaptive365"].trades[0][0],5)
        self.assertLess(a["joint_adaptive_stress365"].cash,a["joint_adaptive365"].cash)
    def test_gap_exit_no_stale_recovery_trade(self):
        _,r=quotes(fast=True,pause_at=6)
        a=r.accounts["joint_adaptive365"]
        self.assertEqual(a.trades[0][1],6)
        self.assertEqual(a.paths[0]["reason"],"GAP")
    def test_pending_rechecks_filter_on_execution_quote(self):
        sim=x.s.Simulation();r=x.Replay()
        for i in range(1,6):
            snap=sample(i)
            q=snap["rows"]["NIFTY_CE"];q.update(bid=10000+300*i,ask=10010+300*i)
            if i==5:q["sell_qty"]=10
            r.event(snap,sim.step(snap))
            if i==4:self.assertEqual(r.accounts["joint365"].pending,"NIFTY_CE")
        a=r.accounts["joint365"]
        self.assertIsNone(a.position);self.assertIsNone(a.pending)
        self.assertEqual(a.confirmations,1);self.assertEqual(a.reasons["LIQUIDITY"],1)
    def test_multi_leg_conflict_not_resolved_by_filter(self):
        a=x.Candidate("joint365")
        snap=sample(4);now=datetime.fromisoformat(snap["received"])
        votes={k:dict(candidate=True) for k in x.s.book.LEGS}
        a.step(now,snap,votes,deque(),4)
        self.assertIsNone(a.pending);self.assertEqual(a.decisions,0)
    def test_bad_reference_fails(self):
        sim=x.s.Simulation();snap=sample(1)
        with self.assertRaises(ValueError):x.Replay().event(snap,dict(sim.step(snap),cash=1))
    def test_open_candidate_invalid_not_zero(self):
        _,r=quotes(n=5,fast=True)
        a=x.account_result(r.accounts["joint_adaptive365"])
        self.assertFalse(a["valid"]);self.assertIsNone(a["net_paise"])
    def test_no_trade_gate_never_passes(self):
        block=x.cohort([])
        gate=x.research_gate(block)["joint_adaptive365"]
        self.assertFalse(gate["numeric_conditions_met"])
        self.assertIn("MIN_CLOSED_TRADES",gate["reasons"])

class Journal(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);(self.root/"owner.lock").touch()
        self.folder=self.root/fixture.BASE.date().isoformat();self.folder.mkdir()
    def make(self,finish=True,fast=False):
        j=x.w.Journal(self.folder)
        for i in range(1,25):
            snap=fixture.fixture(i)
            if fast:
                q=snap["rows"]["NIFTY_CE"];q.update(bid=10000+300*i,ask=10010+300*i)
            j.observe(snap)
        if finish:j.finish(dict(status="BLOCKED",stage="RECEIVE",retries=2))
        else:j.db.close()
    def test_partial_not_prospective(self):
        self.make();before=(self.folder/"events.sqlite").read_bytes()
        r=x.report(self.root,True)
        self.assertEqual((r["partial"]["days"],r["prospective_eligible"]["days"]),(1,0))
        self.assertFalse(r["weights_changed"]);self.assertFalse(r["promotion"])
        self.assertEqual((self.folder/"events.sqlite").read_bytes(),before)
        self.assertEqual(r["days"][0]["accounts"]["reference"]["closed"],1)
    def test_compact_round_trip(self):
        self.make()
        r=x.compact(x.report(self.root))
        self.assertIsNone(r["prospective_eligible"]["accounts"])
        self.assertEqual(r["partial"]["common_days"],1)
        self.assertFalse(r["promotion"]);json.dumps(r,allow_nan=False)
    def test_interrupted_excluded(self):
        self.make(False)
        r=x.report(self.root)
        self.assertEqual(r["excluded_days"],[self.folder.name])
    def test_shared_lock_blocks_active_worker(self):
        self.make()
        with (self.root/"owner.lock").open("rb") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):x.report(self.root)
    def test_common_valid_days_and_missing_metrics(self):
        self.make()
        row=x.read_day(self.folder)
        row["accounts"]["joint365"]["valid"]=False
        c=x.cohort([row])
        self.assertEqual(c["common_days"],0)
        self.assertIsNone(c["accounts"]["reference"]["net_paise"])
        self.assertEqual(c["excluded_dates"],[self.folder.name])
    def test_prospective_filter_still_no_independent_claim(self):
        self.make()
        row=x.read_day(self.folder);row["eligible"]=True
        future=dict(row,day="2026-12-30")
        historic=dict(row,day="2026-12-29")
        with patch.object(x,"read_day",side_effect=[historic,future]):
            (self.root/"2026-12-30").mkdir();(self.root/"2026-12-30"/"events.sqlite").touch()
            r=x.report(self.root)
        self.assertEqual((r["historical_eligible"]["days"],r["prospective_eligible"]["days"]),(1,1))
        self.assertFalse(r["independent_holdout_proven"])
