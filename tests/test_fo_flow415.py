from unittest import TestCase
from dataclasses import replace
from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from nexus_titan.research.fo_orderflow415 import TradePrint,TradeWindow,analyze,profile_levels
from nexus_titan.operations import fo_flow_knowledge415 as k
from nexus_titan.operations.stage118_titan_learn import LearningEvidenceLibrary
from nexus_titan.evolve.governance import GovernedEvolveService

class Flow(TestCase):
    def setUp(self):
        self.w,self.p=k.fixture()
    def run_flow(self,p=None,w=None,as_of=None):
        w=w or self.w
        return analyze(w,self.p if p is None else p,as_of=as_of or w.sealed_at)
    def test_exact_quantities(self):
        r=self.run_flow()
        self.assertEqual((r["volume"],r["buy_volume"],r["sell_volume"],r["delta"]),(150,140,10,130))
        self.assertEqual(r["cvd"],(50,110,140,130))
    def test_profile_conservation(self):
        r=self.run_flow();self.assertEqual(sum(x["volume"] for x in r["profile"]),r["volume"])
        self.assertEqual(sum(x["delta"] for x in r["profile"]),r["delta"])
        self.assertEqual(r["poc_paise"],10000)
        self.assertEqual(r["vwap_paise_ratio"],(1500350,150))
    def test_value_area(self):
        self.assertEqual(profile_levels({100:20,105:50,110:30},5),(105,105,110,80))
    def test_value_area_tie(self):
        self.assertEqual(profile_levels({100:30,105:40,110:30},5),(105,100,105,70))
        self.assertEqual(profile_levels({100:50,105:50},5),(100,100,105,100))
    def test_sparse_profile(self):
        self.assertEqual(profile_levels({100:50,115:50},5),(100,100,115,100))
    def test_span_bound(self):
        with self.assertRaises(ValueError):self.run_flow((replace(self.p[0],price_paise=1000000),*self.p[1:]))
    def test_unknown_disables_all_signed(self):
        r=self.run_flow((replace(self.p[0],aggressor="UNKNOWN"),*self.p[1:]))
        self.assertEqual(r["unknown_aggressor_volume"],50)
        for f in ("cvd","delta","buy_volume","sell_volume","absorption_hypothesis"):self.assertIsNone(r[f])
        self.assertTrue(all(x["delta"] is None for x in r["profile"]))
        self.assertEqual(r["volume"],150)
    def test_unsigned_source(self):
        w=replace(self.w,aggressor_source="UNAVAILABLE")
        r=self.run_flow(tuple(replace(p,aggressor="UNKNOWN") for p in self.p),w)
        self.assertFalse(r["signed_flow_available"])
        with self.assertRaises(ValueError):self.run_flow(w=w)
    def test_no_ohlcv_proxy(self):
        for origin in ("OHLCV","QUOTE","INFERRED"):
            with self.assertRaises(ValueError):replace(self.w,origin=origin)
        with self.assertRaises(ValueError):replace(self.w,aggressor_source="TICK_RULE")
    def test_bad_provenance(self):
        with self.assertRaises(ValueError):replace(self.w,origin="DECLARED_PROVIDER_TRADE_PRINTS")
        with self.assertRaises(ValueError):replace(self.w,aggressor_source="EXPLICIT_PROVIDER")
        with self.assertRaises(ValueError):replace(self.w,reference="")
    def test_declared_provider_not_verified(self):
        w=replace(self.w,origin="DECLARED_PROVIDER_TRADE_PRINTS",aggressor_source="EXPLICIT_PROVIDER")
        r=self.run_flow(w=w)
        self.assertFalse(r["provider_coverage_verified"] or r["provenance_verified"] or r["trade_authorized"])
    def test_absorption_both_sides(self):
        self.assertEqual(self.run_flow()["absorption_hypothesis"],"BUY_PRESSURE_LOW_MOVEMENT")
        p=tuple(replace(x,aggressor="SELL" if x.aggressor=="BUY" else "BUY") for x in self.p)
        self.assertEqual(self.run_flow(p)["absorption_hypothesis"],"SELL_PRESSURE_LOW_MOVEMENT")
    def test_absorption_abstain_for_large_range(self):
        p=(*self.p[:-1],replace(self.p[-1],price_paise=10050))
        self.assertIsNone(self.run_flow(p)["absorption_hypothesis"])
    def test_absorption_abstain_low_volume(self):
        p=tuple(replace(x,quantity=1) for x in self.p)
        self.assertIsNone(self.run_flow(p)["absorption_hypothesis"])
    def test_no_lookahead(self):
        with self.assertRaises(ValueError):self.run_flow(as_of=self.w.sealed_at-timedelta(microseconds=1))
        self.assertEqual(self.run_flow(),self.run_flow(as_of=self.w.sealed_at+timedelta(seconds=30)))
    def test_missing_duplicate_reordered(self):
        for p in (self.p[:-1],(self.p[0],self.p[0],*self.p[2:]),tuple(reversed(self.p))):
            with self.assertRaises(ValueError):self.run_flow(p)
    def test_mixed_contract(self):
        with self.assertRaises(ValueError):self.run_flow((replace(self.p[0],contract="OTHER"),*self.p[1:]))
    def test_late_print(self):
        with self.assertRaises(ValueError):self.run_flow((*self.p[:-1],replace(self.p[-1],received_at=self.w.sealed_at+timedelta(seconds=1))))
    def test_end_exclusive(self):
        p=replace(self.p[-1],event_at=self.w.end,received_at=self.w.end)
        with self.assertRaises(ValueError):self.run_flow((*self.p[:-1],p))
    def test_time_regressions(self):
        p=replace(self.p[-1],event_at=self.p[0].event_at)
        with self.assertRaises(ValueError):self.run_flow((*self.p[:-1],p))
        p=replace(self.p[0],received_at=self.w.sealed_at)
        with self.assertRaises(ValueError):self.run_flow((p,*self.p[1:]))
    def test_off_tick(self):
        with self.assertRaises(ValueError):self.run_flow((replace(self.p[0],price_paise=10001),*self.p[1:]))
    def test_strict_numbers(self):
        for field,v in (("quantity",True),("price_paise",0),("sequence",1.5),("quantity",-1),("aggressor","INFERRED")):
            with self.assertRaises(ValueError):replace(self.p[0],**{field:v})
    def test_no_naive_or_reversed_timestamps(self):
        with self.assertRaises(ValueError):replace(self.p[0],event_at=datetime(2026,1,1))
        with self.assertRaises(ValueError):replace(self.p[0],received_at=self.p[0].event_at-timedelta(seconds=1))
    def test_coverage_window_bounds(self):
        for changes in (dict(coverage_declared=False),dict(last_sequence=20001),dict(tick_paise=0),
                        dict(end=self.w.start),dict(sealed_at=self.w.start)):
            with self.assertRaises(ValueError):replace(self.w,**changes)
    def test_empty_no_fabricated_value(self):
        with self.assertRaises(ValueError):self.run_flow(())
    def test_determinism(self):
        self.assertEqual(self.run_flow(),self.run_flow(list(self.p)))

class Integration(TestCase):
    def setUp(self):
        t=TemporaryDirectory();self.addCleanup(t.cleanup)
        self.lib=LearningEvidenceLibrary(Path(t.name)/"learn.sqlite");self.addCleanup(self.lib.close)
        self.gov=GovernedEvolveService()
    def test_demo_52_concepts(self):
        r=k.demo();self.assertEqual(r["total_concepts"],52);self.assertTrue(r["idempotent"])
        self.assertEqual(r["proposal_status"],"PROPOSED")
        self.assertFalse(r["production_library_written"] or r["live_trading_enabled"] or r["actual_feed_verified"])
        self.assertEqual(r["broker_orders"],0)
    def test_dedupe_governance(self):
        a=k.import_concepts(self.lib,reference="spec",rights="USER_OWNED")
        self.assertEqual(a,k.import_concepts(self.lib,reference="spec",rights="USER_OWNED"))
        self.assertEqual(len(self.lib.excerpts()),10)
        for e in a.values():self.assertEqual(e.confidence,"UNVERIFIED")
        r=k.propose_flow(self.lib,self.gov,name="point_of_control",evidence_id=a["point_of_control"].evidence_id,instrument="NIFTY",timeframe="1m")
        self.assertEqual(r.status,"PROPOSED");self.assertFalse(r.trade_authorized or r.strategy_promotion_enabled)
    def test_wrong_stale_rights(self):
        with self.assertRaises(PermissionError):k.import_concepts(self.lib,reference="spec",rights="UNKNOWN")
        e=k.import_concepts(self.lib,reference="spec",rights="USER_OWNED")["point_of_control"]
        with self.assertRaises(ValueError):k.propose_flow(self.lib,self.gov,name="value_area",evidence_id=e.evidence_id,instrument="NIFTY",timeframe="1m")
        self.lib.annotate_evidence(e.evidence_id,status="STALE",reviewer="reviewer",independent_evidence="review")
        with self.assertRaises(ValueError):k.propose_flow(self.lib,self.gov,name="point_of_control",evidence_id=e.evidence_id,instrument="NIFTY",timeframe="1m")
