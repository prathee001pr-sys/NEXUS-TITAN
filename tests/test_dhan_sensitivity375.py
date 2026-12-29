from collections import deque
from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import fcntl
import json

from nexus_titan.operations import dhan_sensitivity375 as x, dhan_evidence347 as fixture
from test_dhan_session_watch import sample


def prepare(count=6, depth=10, fast=False):
    snaps=[sample(i) for i in range(1,count+1)]
    for i,snap in enumerate(snaps,1):
        q=snap["rows"]["NIFTY_CE"];q["sell_qty"]=depth
        if fast:q.update(bid=10000+300*i,ask=10010+300*i)
    hist=deque((datetime.fromisoformat(q["received"]),q) for q in snaps[:-1])
    return snaps,hist


class Features(TestCase):
    def test_depth_ablation(self):
        snaps,h=prepare()
        f=x.features(h,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
        self.assertFalse(f["depth"]);self.assertTrue(f["tight"])
        self.assertTrue(f["one_lot"]);self.assertTrue(f["rolling"])
        self.assertEqual(f["rolling_depth_min_lots"],1)
        self.assertEqual(x.veto("depth",f),("DEPTH",));self.assertEqual(x.veto("spread",f),())
    def test_threshold_only_earlier_quotes(self):
        snaps,h=prepare()
        now=datetime.fromisoformat(snaps[-1]["received"])
        first=x.features(h,now,snaps[-1],"NIFTY_CE")
        snaps[-1]["rows"]["NIFTY_CE"]["ask"]+=1000
        second=x.features(h,now,snaps[-1],"NIFTY_CE")
        self.assertEqual(first["rolling_spread_cap_bps"],second["rolling_spread_cap_bps"])
        self.assertFalse(second["rolling"]);self.assertFalse(second["one_lot"])
    def test_caps_and_floor(self):
        snaps,h=prepare(depth=1000)
        for _,v in h:v["rows"]["NIFTY_CE"]["ask"]+=1000
        f=x.features(h,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
        self.assertEqual(f["rolling_spread_cap_bps"],30)
        self.assertEqual(f["rolling_depth_min_lots"],2)
        self.assertFalse(f["rolling"])
    def test_warmup_and_gap(self):
        snaps,h=prepare(count=4)
        f=x.features(h,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
        self.assertIsNone(f["rolling"]);self.assertEqual(x.veto("rolling",f),("ROLLING_WARMUP",))
        base=datetime.fromisoformat(snaps[-1]["received"])
        self.assertIsNone(x.features(h,base+timedelta(seconds=30),snaps[-1],"NIFTY_CE"))
    def test_future_history_denied(self):
        snaps,h=prepare();now=datetime.fromisoformat(snaps[-1]["received"])
        h.append((now+timedelta(seconds=1),snaps[-1]))
        with self.assertRaises(ValueError):x.features(h,now,snaps[-1],"NIFTY_CE")
    def test_half_cost_not_full_hurdle(self):
        snaps,h=prepare(fast=True)
        f=x.features(h,datetime.fromisoformat(snaps[-1]["received"]),snaps[-1],"NIFTY_CE")
        self.assertEqual(f["half_cost"],2*f["movement_paise"]>=f["stressed_hurdle_paise"])
    def test_percentiles_exact(self):
        self.assertEqual(x.percentile([4,1,2,3],75),3)
        self.assertEqual(x.percentile([4,1,2,3],25),1)


def replay(count=24,depth=10,fast=False,gap=None):
    sim=x.s.Simulation();r=x.Replay()
    for i in range(1,count+1):
        if gap==i:
            sim.pause();r.event(None,sim.summary("PAUSED_RECONNECT"))
        snap=sample(i)
        q=snap["rows"]["NIFTY_CE"];q["sell_qty"]=depth
        if fast:q.update(bid=10000+i*300,ask=10010+i*300)
        r.event(snap,sim.step(snap))
        if sim.halted:break
    return sim,r


class Portfolios(TestCase):
    def test_depth_and_spread_ablation(self):
        sim,r=replay()
        self.assertEqual(r.accounts["reference"].cash,sim.cash)
        self.assertEqual(r.accounts["depth_only375"].trades,[])
        self.assertTrue(r.accounts["spread_only375"].trades)
        self.assertTrue(r.accounts["one_lot375"].trades)
    def test_independent_rolling_next_quote(self):
        _,r=replay(fast=True)
        a=r.accounts["rolling_joint375"]
        self.assertTrue(a.trades);self.assertGreaterEqual(a.trades[0][0],6)
        self.assertLess(r.accounts["rolling_joint_stress375"].cash,a.cash)
    def test_gap_exit_and_warmup(self):
        _,r=replay(fast=True,gap=7)
        a=r.accounts["rolling_joint375"]
        self.assertEqual(a.trades[0][1],7)
        self.assertEqual(a.paths[0]["reason"],"GAP")
    def test_recheck_blocks_widened_quote(self):
        sim=x.s.Simulation();r=x.Replay()
        for i in range(1,7):
            snap=sample(i);q=snap["rows"]["NIFTY_CE"]
            q.update(bid=10000+300*i,ask=10010+300*i,sell_qty=10)
            if i==6:q["ask"]+=20
            r.event(snap,sim.step(snap))
            if i==5:self.assertEqual(r.accounts["rolling_liq375"].pending,"NIFTY_CE")
        a=r.accounts["rolling_liq375"]
        self.assertIsNone(a.position);self.assertIsNone(a.pending);self.assertEqual(a.reasons["ROLLING"],1)
    def test_conflicting_legs_not_resolved(self):
        a=x.Candidate("rolling_liq375");snap=sample(5)
        a.step(datetime.fromisoformat(snap["received"]),snap,{k:dict(candidate=True) for k in x.s.book.LEGS},deque(),5)
        self.assertIsNone(a.pending);self.assertEqual(a.decisions,0)


class Reports(TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);(self.root/"owner.lock").touch()
        self.folder=self.root/fixture.BASE.date().isoformat();self.folder.mkdir()
    def make(self,finish=True):
        j=x.w.Journal(self.folder)
        for i in range(1,25):
            q=fixture.fixture(i);q["rows"]["NIFTY_CE"]["sell_qty"]=10
            j.observe(q)
        if finish:j.finish(dict(status="BLOCKED",stage="RECEIVE",retries=2))
        else:j.db.close()
    def test_funnel_reconciled_on_same_opportunities(self):
        self.make();before=(self.folder/"events.sqlite").read_bytes()
        r=x.report(self.root,True);f=r["partial"]["funnel"]
        self.assertEqual(r["eligible_days"],0);self.assertEqual(f["strict_liquidity_pass"],0)
        self.assertGreater(f["strict_depth_fail"],0);self.assertEqual(f["strict_spread_fail"],0)
        self.assertGreater(f["rolling_pass"],0);self.assertEqual(x.validate_funnel(f),f)
        self.assertEqual(before,(self.folder/"events.sqlite").read_bytes())
    def test_pair_exclusion_not_zero(self):
        self.make();r=x.read_day(self.folder)
        r["accounts"]["rolling_joint375"]["valid"]=False
        pair=x.pair_summary([r],"rolling_joint375","reference")
        self.assertEqual(pair["common_days"],0);self.assertIsNone(pair["net_paise"])
        self.assertEqual(pair["excluded_dates"],[self.folder.name])
        self.assertEqual(x.pair_summary([r],"one_lot375","reference")["common_days"],1)
    def test_stress_matched_reference(self):
        self.make();r=x.report(self.root)
        p=r["partial"]["pairs"]["rolling_joint_stress375"]
        self.assertEqual(p["reference"],"reference_stress")
        self.assertEqual(p["net_paise"]-p["reference_net_paise"],p["delta_paise"])
    def test_gate_empty_never_pass(self):
        self.assertFalse(x.gate([])["numeric_conditions_met"])
        self.assertFalse(x.gate([])["promotion"])
        self.assertIn("STRESS_REFERENCE_NOT_BEATEN",x.gate([])["reasons"])
    def test_interrupted_excluded(self):
        self.make(False);r=x.report(self.root)
        self.assertEqual(r["excluded_days"],[self.folder.name])
    def test_worker_lock_blocks(self):
        self.make()
        with (self.root/"owner.lock").open("rb") as lk:
            fcntl.flock(lk,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):x.report(self.root)
    def test_compact_safe_and_no_promotion(self):
        self.make();r=x.compact(x.report(self.root))
        self.assertIsNone(r["prospective_eligible"]["pairs"])
        self.assertFalse(r["weights_changed"]);self.assertFalse(r["promotion"])
        json.dumps(r,allow_nan=False)
