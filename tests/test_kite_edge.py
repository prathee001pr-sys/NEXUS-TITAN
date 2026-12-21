from datetime import timedelta
from decimal import Decimal as D
from unittest import TestCase

from nexus_titan.data.kite_readonly import MarketDataDenied
from nexus_titan.operations import kite_edge as edge


class GateTests(TestCase):
    def setUp(self):
        self.raw, self.samples, _ = edge.fixture(48, retest=True)
        self.start = self.samples[0].received
        self.cutoff = self.start - timedelta(seconds=1)
        self.groups = (("bull_call/4", 10, 10000, 8), ("bull_call/5", 10, 100, 0))
        self.model = edge.FrozenEdge(self.cutoff, self.groups)

    def simulate(self, model=None, samples=None, **options):
        args = dict(capital=20000, slippage_bps=25, close_from=6, regime_filter=True,
                    loss_budget=200, edge_model=model or self.model)
        args.update(options)
        return edge.review_chain(self.raw, samples or self.samples, **args)["body"]

    def test_minimum(self):
        self.assertEqual(self.model.estimate("bull_call/4", D("9"))["status"], "ALLOW")
        self.assertEqual(self.model.estimate("bull_call/4", D("9.01"))["status"], "BELOW_HURDLE")

    def test_sparse(self):
        small = edge.FrozenEdge(self.cutoff, (("bull_call/4",5,2000,5),))
        for key in ("bull_call/4", "bear_put/5"):
            self.assertEqual(small.estimate(key, D("0"))["status"], "SPARSE")

    def test_negative(self):
        for drag in (D("-1"),D("NaN"),D("Infinity"),True):
            self.assertRaises(MarketDataDenied,self.model.estimate,"bull_call/4",drag)

    def test_invalid_evidence(self):
        for groups in (self.groups*2, (("unknown",10,0,2),), (("bull_call/4",10,1,11),),
                       (("bull_call/4",1,5001,1),), (("bull_call/4",True,10,0),)):
            self.assertRaises(MarketDataDenied,edge.FrozenEdge,self.cutoff,groups)

    def test_invalid_limits(self):
        self.assertRaises(MarketDataDenied,edge.FrozenEdge,self.cutoff,self.groups,5)
        self.assertRaises(MarketDataDenied,edge.FrozenEdge,self.cutoff,self.groups,6,0)

    def test_fit_boundary(self):
        self.assertRaises(MarketDataDenied,edge.fit,[])
        self.assertRaises(MarketDataDenied,edge.fit,[dict(index=0)]*48)

    def test_no_training_overlap(self):
        self.assertRaises(MarketDataDenied,self.simulate,edge.FrozenEdge(self.start,self.groups))

    def test_mismatched_protocol(self):
        for kw in (dict(capital=10000),dict(lots=2),dict(close_from=5),dict(regime_filter=False),
                   dict(loss_budget=None),dict(slippage_bps=0)):
            self.assertRaises(MarketDataDenied,self.simulate,**kw)

    def test_first_allowed_second_blocked(self):
        body = self.simulate()
        self.assertEqual([h["result"] for h in body["history"][4:7]],["OPENED","COST_VETO","CLOSED"])
        self.assertFalse(body["portfolio"]["positions"])
        self.assertEqual(len(body["portfolio"]["closed"]),1)

    def test_halt_drains(self):
        body = self.simulate(halt_at=5)
        self.assertEqual(body["history"][5]["result"],"CLOSED")
        self.assertFalse(body["portfolio"]["positions"])

    def test_earlier_decision_unaffected_by_exit(self):
        a = self.simulate()
        b = self.simulate(samples=self.samples[:7])
        self.assertEqual(a["history"][4]["edge"], b["history"][4]["edge"])

    def test_digest(self):
        other = edge.FrozenEdge(self.cutoff,self.groups,hurdle_paise=101)
        self.assertNotEqual(self.model.pin,other.pin)
        self.assertNotEqual(self.simulate()["input_digest"],self.simulate(other)["input_digest"])

    def test_no_model_evidence(self):
        empty = edge.FrozenEdge(self.cutoff,())
        row = edge.replay(48, empty)
        self.assertFalse(row["closed"])
        self.assertEqual(row["decisions"][0]["result"], "COST_VETO")

    def test_control_reconciliation(self):
        pair = dict(reference=edge.replay(48),filtered=edge.replay(48,self.model))
        r = edge.summarize([pair],self.model)
        self.assertEqual(r["reference"]["closed"],2)
        self.assertEqual(r["filtered"]["closed"],1)
        self.assertEqual(r["calibration"]["sample_count"],2)
        self.assertFalse(r["calibration"]["sufficient_evidence"])

    def test_costs_include_both_sides(self):
        r = self.simulate()
        self.assertGreater(D(r["history"][4]["edge"]["drag"]),D("4"))
        self.assertFalse(r["paper_order_authorized"])
        self.assertFalse(r["strategy_promotion_authorized"])
        self.assertEqual(r["broker_orders_transmitted"],0)
