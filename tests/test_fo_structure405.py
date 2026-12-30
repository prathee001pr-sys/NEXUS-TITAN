from datetime import datetime,timedelta,timezone
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from nexus_titan.research import fo_structure405 as s
from nexus_titan.research.fo_candlesticks395 import Candle
from nexus_titan.operations import fo_structure_knowledge405 as k
from nexus_titan.operations import fo_knowledge395 as candle_knowledge
from nexus_titan.operations.stage118_titan_learn import LearningEvidenceLibrary
from nexus_titan.evolve.governance import GovernedEvolveService

BASE=datetime(2026,12,21,4,tzinfo=timezone.utc)
TREND=[100,102,105,102,100,98,101,104,107,104,102,99,103,108,105,98]
DOUBLE=[100,102,105,102,100,98,101,104,105,103,101,97,96]

def barset(xs,overrides=None):
    overrides=overrides or {}
    return tuple(Candle(BASE+timedelta(minutes=i),v,*overrides.get(i,(v+.4,v-.4)),v) for i,v in enumerate(xs))

def replay(b):return s.scan(b,as_of=b[-1].close_time,minutes=1)
def evs(b):return replay(b)["events"]
def pivots(pairs):
    return tuple(s.Pivot(side,i*3,price,BASE+timedelta(minutes=i*3),BASE+timedelta(minutes=i*3+2)) for i,(side,price) in enumerate(pairs))

class Structure(TestCase):
    def test_confirmed_pivot_delay(self):
        b=barset(TREND)
        self.assertEqual(replay(b[:4])["pivots"],())
        p=replay(b[:5])["pivots"][0]
        self.assertEqual(p.index,2);self.assertEqual(p.available_at,b[4].close_time)
        self.assertEqual(replay(b[:4])["snapshots"][-1].resistance,None)
        self.assertEqual(replay(b[:5])["snapshots"][-1].resistance,p.price)
    def test_no_ambiguous_outside_or_equal_pivot(self):
        b=barset([100,100,100,100,100],{2:(110,90)})
        self.assertIsNone(s.pivot_at(b,4))
        self.assertEqual(replay(barset([100]*8))["pivots"],())
    def test_bos_choch_and_initial(self):
        b=barset(TREND);e=evs(b)
        self.assertIn(("initial_break","up",8),[(x.kind,x.direction,x.index) for x in e])
        self.assertIn(("bos","up",13),[(x.kind,x.direction,x.index) for x in e])
        self.assertIn(("choch","down",15),[(x.kind,x.direction,x.index) for x in e])
    def test_mirrored_direction(self):
        e=evs(barset([300-v for v in TREND]))
        self.assertIn(("bos","down"),[(x.kind,x.direction) for x in e])
        self.assertIn(("choch","up"),[(x.kind,x.direction) for x in e])
    def test_no_duplicate_break_per_anchor(self):
        e=evs(barset(TREND+[94,103,94,103,94]))
        z=[(x.direction,x.anchor_indices) for x in e if x.kind in ("initial_break","bos","choch")]
        self.assertEqual(len(z),len(set(z)))
    def test_wick_without_close_break(self):
        b=barset([100,102,105,102,100,98,101,104,104,103],{8:(107,103.6)})
        e=evs(b)
        self.assertIn(("wick_rejection",8),[(x.kind,x.index) for x in e])
        self.assertFalse(any(x.kind in ("bos","choch","initial_break") for x in e))
    def test_retest_then_fakeout_at_actual_bar(self):
        b=barset([100,102,105,102,100,98,101,104,107,106,107,104],{9:(106.4,105.4)})
        e=evs(b)
        self.assertIn(("retest_hold",9),[(x.kind,x.index) for x in e])
        self.assertIn(("failed_break",11),[(x.kind,x.index) for x in e])
        self.assertFalse(any(x.kind=="failed_break" for x in evs(b[:11])))
    def test_failed_break_after_window_not_backdated(self):
        b=barset([100,102,105,102,100,98,101,104,107,108,109,110,104])
        self.assertFalse(any(e.kind=="failed_break" and e.anchor_indices==(2,) for e in evs(b)))
    def test_double_top_confirmed_and_inverse(self):
        e=evs(barset(DOUBLE))
        self.assertIn(("double_top","down",11),[(x.kind,x.direction,x.index) for x in e])
        e=evs(barset([300-v for v in DOUBLE]))
        self.assertIn(("double_bottom","up",11),[(x.kind,x.direction,x.index) for x in e])
    def test_no_confirmation_before_neckline_break(self):
        self.assertFalse(any(e.kind=="double_top" for e in evs(barset(DOUBLE[:11]))))
    def test_all_eight_geometry_cases(self):
        fixtures={
          "double_top":[("high",110),("low",100),("high",110)],
          "double_bottom":[("low",100),("high",110),("low",100)],
          "head_shoulders":[("high",110),("low",100),("high",115),("low",100),("high",110)],
          "inverse_head_shoulders":[("low",100),("high",110),("low",95),("high",110),("low",100)],
          "ascending_triangle":[("high",110),("low",100),("high",110),("low",102)],
          "descending_triangle":[("high",110),("low",100),("high",108),("low",100)],
          "symmetrical_triangle":[("high",110),("low",100),("high",108),("low",102)],
          "rectangle":[("high",110),("low",100),("high",110),("low",100)]}
        self.assertEqual(set(fixtures),set(s.PATTERNS))
        for name,data in fixtures.items():
            with self.subTest(name=name):
                ps=pivots(data);i=ps[-1].index+2
                self.assertIn(name,[x[0] for x in s.formations(ps,i)])
    def test_diverging_channel_not_triangle(self):
        p=pivots([("high",110),("low",100),("high",112),("low",98)])
        self.assertFalse(s.formations(p,11))
    def test_trendline_bounded_and_positive(self):
        a,b=pivots([("low",100),("low",102)])
        self.assertAlmostEqual(s.line_at(a,b,6),104)
        self.assertIsNone(s.line_at(a,b,24))
    def test_support_touch_clustering(self):
        r=replay(barset(DOUBLE))
        self.assertEqual(r["snapshots"][10].resistance_touches,2)
    def test_prefix_invariance_every_bar(self):
        b=barset(TREND);whole=replay(b)
        for n in range(1,len(b)+1):
            r=replay(b[:n]);at=b[n-1].close_time
            self.assertEqual(r["pivots"],tuple(p for p in whole["pivots"] if p.available_at<=at))
            self.assertEqual(r["events"],tuple(e for e in whole["events"] if e.available_at<=at))
            self.assertEqual(r["snapshots"],whole["snapshots"][:n])
    def test_reject_future_open_gap(self):
        b=barset(TREND[:5])
        with self.assertRaises(ValueError):s.scan(b,as_of=b[-2].close_time,minutes=1)
        with self.assertRaises(ValueError):replay(b[:-1]+(replace(b[-1],closed=False),))
        with self.assertRaises(ValueError):replay(b[:2]+b[3:])
    def test_no_orders_or_permission(self):
        r=replay(barset(TREND))
        self.assertFalse(r["trade_authorized"])
        self.assertTrue(all(e.research_only and not e.trade_authorized for e in r["events"]))

class Integration(TestCase):
    def setUp(self):
        t=TemporaryDirectory();self.addCleanup(t.cleanup)
        self.lib=LearningEvidenceLibrary(Path(t.name)/"learn.sqlite");self.addCleanup(self.lib.close)
        self.gov=GovernedEvolveService()
    def test_42_concepts_same_library_dedup(self):
        a=candle_knowledge.import_concepts(self.lib,reference="guide",rights="USER_OWNED")
        b=k.import_concepts(self.lib,reference="spec",rights="USER_OWNED")
        self.assertEqual(b,k.import_concepts(self.lib,reference="spec",rights="USER_OWNED"))
        self.assertEqual(len(a),26);self.assertEqual(len(b),16);self.assertEqual(len(self.lib.excerpts()),42)
    def test_propose_and_unverified(self):
        e=k.import_concepts(self.lib,reference="spec",rights="USER_OWNED")["choch"]
        self.assertEqual(e.confidence,"UNVERIFIED")
        r=k.propose_structure(self.lib,self.gov,name="choch",evidence_id=e.evidence_id,instrument="NIFTY",timeframe="5m")
        self.assertEqual(r.status,"PROPOSED");self.assertFalse(r.trade_authorized)
        self.assertFalse(r.strategy_promotion_enabled);self.assertEqual(self.gov.snapshot().experiment_count,1)
    def test_wrong_stale_and_rights(self):
        with self.assertRaises(PermissionError):k.import_concepts(self.lib,reference="spec",rights="UNKNOWN")
        e=k.import_concepts(self.lib,reference="spec",rights="USER_OWNED")["bos"]
        with self.assertRaises(ValueError):k.propose_structure(self.lib,self.gov,name="choch",evidence_id=e.evidence_id,instrument="NIFTY",timeframe="5m")
        self.lib.annotate_evidence(e.evidence_id,status="STALE",reviewer="reviewer",independent_evidence="review")
        with self.assertRaises(ValueError):k.propose_structure(self.lib,self.gov,name="bos",evidence_id=e.evidence_id,instrument="NIFTY",timeframe="5m")
    def test_demo_readonly(self):
        r=k.demo();self.assertEqual(r["total_concepts"],42)
        self.assertFalse(r["production_library_written"]);self.assertEqual(r["broker_orders"],0)
