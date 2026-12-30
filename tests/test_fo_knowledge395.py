from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from dataclasses import replace

from nexus_titan.research import fo_candlesticks395 as p
from nexus_titan.operations import fo_knowledge395 as k
from nexus_titan.operations.stage118_titan_learn import LearningEvidenceLibrary
from nexus_titan.evolve.governance import GovernedEvolveService

BASE=datetime(2026,12,21,4,0,tzinfo=timezone.utc)
def bars(rows):
    return tuple(p.Candle(BASE+timedelta(minutes=i),*v,volume=100+i) for i,v in enumerate(rows))
def flip(rows):
    return [(200-o,200-l,200-h,200-c) for o,h,l,c in rows]

DOWN=[(112,113,109,110),(109,110,106,107),(106,107,103,104)]
UP=flip(DOWN)
LOWER=(103,105,95,105)
UPPER=(103,111,103,105)
MARU=(100,110,100,110)
DOJI_LOW=(105,105,95,105)
SPIN=(104,110,98,106)
DOJI=(104,110,98,104)
ENG=[(110,111,103,104),(103,113,102,112)]
HAR=[(110,111,99,100),(103,107,102,106)]
PIERCE=[(110,111,99,100),(98,108,97,107)]
TWEEZE=[(110,111,99,101),(101,110,99,109)]
STAR=[(110,111,99,100),(98,100,96,99),(99,110,98,109)]
SOLDIERS=[(100,108,99,107),(105,114,104,113),(111,120,110,119)]
RISE=[(100,111,99,110),(109,110,105,106),(108,109,104,105),(107,108,103,104),(104,114,103,113)]
INSIDE=HAR+[(106,114,105,113)]
CASES={
 "hammer":DOWN+[LOWER], "inverted_hammer":DOWN+[UPPER],
 "bullish_marubozu":[MARU],"dragonfly_doji":[DOJI_LOW],
 "hanging_man":UP+[LOWER],"shooting_star":UP+[UPPER],
 "bearish_marubozu":flip([MARU]),"gravestone_doji":flip([DOJI_LOW]),
 "spinning_top":[SPIN],"doji":[DOJI],
 "bullish_engulfing":ENG,"bearish_engulfing":flip(ENG),
 "bullish_harami":HAR,"bearish_harami":flip(HAR),
 "piercing_line":PIERCE,"dark_cloud_cover":flip(PIERCE),
 "tweezer_bottom":TWEEZE,"tweezer_top":flip(TWEEZE),
 "morning_star":STAR,"evening_star":flip(STAR),
 "three_white_soldiers":SOLDIERS,"three_black_crows":flip(SOLDIERS),
 "rising_three_methods":RISE,"falling_three_methods":flip(RISE),
 "three_inside_up":INSIDE,"three_inside_down":flip(INSIDE)
}

class Patterns(TestCase):
    def test_all_26_positive_geometry(self):
        self.assertEqual(set(CASES),set(p.PATTERNS))
        for name,rows in CASES.items():
            with self.subTest(name=name):
                b=bars(rows);hits=p.observations(b,as_of=b[-1].close_time,minutes=1)
                self.assertIn(name,[x.pattern for x in hits])
    def test_all_26_flat_negative(self):
        for name in p.PATTERNS:
            with self.subTest(name=name):self.assertFalse(p.shape(name,bars([(100,100,100,100)]*8)))
    def test_context_disambiguation(self):
        self.assertTrue(p.shape("hammer",bars(DOWN+[LOWER])))
        self.assertFalse(p.shape("hanging_man",bars(DOWN+[LOWER])))
        self.assertTrue(p.shape("hanging_man",bars(UP+[LOWER])))
        self.assertFalse(p.shape("hammer",bars([LOWER])))
    def test_confirmation_only_after_next_close(self):
        b=bars(ENG+[(112,116,111,115)])
        formation=p.observations(b[:-1],as_of=b[-2].close_time,minutes=1)
        x=next(z for z in formation if z.pattern=="bullish_engulfing")
        y=next(z for z in p.observations(b,as_of=b[-1].close_time,minutes=1,confirm=True)
               if z.pattern=="bullish_engulfing")
        self.assertEqual(x.confirmation,"pending");self.assertEqual(y.confirmation,"up_break")
        self.assertEqual(x.formed_at,y.formed_at);self.assertGreater(y.available_at,x.available_at)
        self.assertFalse(y.trade_authorized)
    def test_failed_confirmation(self):
        b=bars(ENG+[(112,116,109,111)])
        y=next(z for z in p.observations(b,as_of=b[-1].close_time,minutes=1,confirm=True) if z.pattern=="bullish_engulfing")
        self.assertEqual(y.confirmation,"not_confirmed")
    def test_future_and_open_rejected(self):
        b=bars(ENG)
        with self.assertRaises(ValueError):p.observations(b,as_of=b[0].close_time,minutes=1)
        with self.assertRaises(ValueError):p.observations((b[0],replace(b[1],closed=False)),as_of=b[1].close_time,minutes=1)
    def test_gap_duplicate_and_reverse_rejected(self):
        b=bars(ENG)
        for seq in [(b[0],replace(b[1],close_time=b[1].close_time+timedelta(minutes=1))), (b[0],b[0]), b[::-1]]:
            with self.assertRaises(ValueError):p.observations(seq,as_of=BASE+timedelta(minutes=5),minutes=1)
    def test_invalid_numeric_and_naive(self):
        for row in [(100,99,98,100),(100,101,98,float("nan")),(True,101,98,100)]:
            with self.assertRaises(ValueError):bars([row])
        with self.assertRaises(ValueError):p.Candle(BASE.replace(tzinfo=None),100,101,99,100)
    def test_volume_and_level_context_unknown(self):
        b=bars(ENG)
        x=next(z for z in p.observations(b,as_of=b[-1].close_time,minutes=1) if z.pattern=="bullish_engulfing")
        self.assertIsNone(x.above_prior_volume);self.assertEqual(x.context_level,"unknown")
    def test_volume_uses_prior_not_confirmation(self):
        b=bars(DOWN+DOWN+ENG)
        x=next(z for z in p.observations(b,as_of=b[-1].close_time,minutes=1) if z.pattern=="bullish_engulfing")
        self.assertTrue(x.above_prior_volume)
        missing=tuple(replace(c,volume=None) for c in b)
        x=next(z for z in p.observations(missing,as_of=b[-1].close_time,minutes=1) if z.pattern=="bullish_engulfing")
        self.assertIsNone(x.above_prior_volume)

class Integration(TestCase):
    def setUp(self):
        t=TemporaryDirectory();self.addCleanup(t.cleanup)
        self.lib=LearningEvidenceLibrary(Path(t.name)/"learn.sqlite");self.addCleanup(self.lib.close)
        self.gov=GovernedEvolveService()
    def test_import_into_existing_schema_idempotent(self):
        a=k.import_concepts(self.lib,reference="authorized guide",rights="EXPLICITLY_AUTHORIZED")
        b=k.import_concepts(self.lib,reference="authorized guide",rights="EXPLICITLY_AUTHORIZED")
        self.assertEqual(a,b);self.assertEqual(len(self.lib.excerpts()),26)
        self.assertTrue(all(e.confidence=="UNVERIFIED" and not e.trade_authorized for e in a.values()))
        self.assertEqual(a["three_inside_up"].citation_anchor,"page:7")
    def test_rights_required(self):
        with self.assertRaises(PermissionError):k.import_concepts(self.lib,reference="guide",rights="UNKNOWN")
        self.assertEqual(len(self.lib.excerpts()),0)
    def test_governed_proposal(self):
        e=k.import_concepts(self.lib,reference="authorized guide",rights="USER_OWNED")["hammer"]
        result=k.propose_pattern(self.lib,self.gov,name="hammer",evidence_id=e.evidence_id,instrument="NIFTY",timeframe="5m")
        self.assertEqual(result.status,"PROPOSED");self.assertEqual(result.evidence_id,e.evidence_id)
        self.assertFalse(result.trade_authorized);self.assertFalse(result.strategy_promotion_enabled)
        self.assertEqual(self.gov.snapshot().experiment_count,1)
    def test_wrong_or_stale_evidence_rejected(self):
        e=k.import_concepts(self.lib,reference="authorized guide",rights="USER_OWNED")["hammer"]
        with self.assertRaises(ValueError):k.propose_pattern(self.lib,self.gov,name="doji",evidence_id=e.evidence_id,instrument="NIFTY",timeframe="5m")
        self.lib.annotate_evidence(e.evidence_id,status="STALE",reviewer="reviewer",independent_evidence="needs review")
        with self.assertRaises(ValueError):k.propose_pattern(self.lib,self.gov,name="hammer",evidence_id=e.evidence_id,instrument="NIFTY",timeframe="5m")
        self.assertEqual(self.gov.snapshot().experiment_count,0)
    def test_demo_is_temporary(self):
        r=k.demo();self.assertEqual(r["catalog_count"],26)
        self.assertFalse(r["production_library_written"]);self.assertFalse(r["promotion"])
