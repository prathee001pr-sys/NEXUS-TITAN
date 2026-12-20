import json
import struct
import unittest
from datetime import datetime, timedelta
from dataclasses import replace

from nexus_titan.data.kite_readonly import IST, MarketDataDenied
from nexus_titan.operations.kite_chain_review import Sample, review_chain
from nexus_titan.operations.stage130_greeks_iv import estimate_option

T = datetime(2026,12,18,10,tzinfo=IST)
EXP = datetime(2026,12,31,15,30,tzinfo=IST)
PAIRS = [(s,k) for s in ("CE","PE") for k in (90,95,100,105,110)]
MASTER = ("instrument_token,tradingsymbol,name,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"+
          "".join(f"{i},{s}{k},NIFTY,2026-12-31,{k},0.05,10,{s},NFO-OPT,NFO\n"
                  for i,(s,k) in enumerate(PAIRS,1))).encode()


def sample(i, spot=100, *, depth=100, mult=1, iv=.8, volume=200, skip=()):
    now = T+timedelta(seconds=i)
    ts = int(now.timestamp())
    data = b""
    for token,(side,k) in enumerate(PAIRS,1):
        if token in skip:
            continue
        price = estimate_option(spot=spot,strike=k,years=(EXP-now).total_seconds()/31536000,
                                rate=0,side=side,volatility=iv).price
        mid = 5*round(price*20)
        b = bytearray(184)
        for off,value in [(0,token),(4,mid),(16,volume),(44,ts),(60,ts),
                          (48,mult*(100 if side=="CE" else 200)),
                          (64,depth),(68,mid-5),(124,depth),(128,mid+5)]:
            struct.pack_into(">I",b,off,value)
        data += b"\x00\xb8"+b
    return Sample(now,spot*100,struct.pack(">H",len(data)//186)+data)


def run(*samples, capital=100000, master=MASTER, **kw):
    return review_chain(master,samples,capital=capital,**kw)["body"]


class Review(unittest.TestCase):
    def setUp(self):
        self.a,self.b,self.c = sample(0,99),sample(1),sample(2,101)

    def test_metrics(self):
        r = run(self.a,self.b,sample(2,iv=.9,mult=2))
        e = r["history"][-1]
        self.assertAlmostEqual(e["atm_iv"],.9,delta=.005)
        self.assertEqual((e["iv_percentile"],e["pcr"],e["max_pain"]),(100,2,105))
        self.assertEqual(r["last_chain"]["NFO:PE100"]["oi_change"],200)
        self.assertIsNone(r["history"][0]["iv_percentile"])

    def test_parity(self):
        rows = run(self.a,self.b,sample(2))["last_chain"]
        c,p = (rows["NFO:"+s+"100"] for s in ("CE","PE"))
        self.assertAlmostEqual(c["delta"]-p["delta"],1)
        for k in ("gamma","vega_point","theta_day"):
            self.assertAlmostEqual(c[k],p[k])

    def test_causal(self):
        r = run(self.a,self.b,self.c)
        d = r["history"][1]["decision"]
        self.assertEqual(d["shape"],"bull_call")
        self.assertEqual(len(r["portfolio"]["positions"]),1)
        self.assertEqual(r["history"][2]["result"],"OPENED")
        self.assertEqual(d,run(self.a,self.b,sample(2,96))["history"][1]["decision"])

    def test_bear(self):
        r = run(sample(0,101),self.b,sample(2,99))
        self.assertEqual(r["portfolio"]["positions"]["2"]["shape"],"bear_put")

    def test_disagreement(self):
        r = run(self.a,replace(sample(1,98),spot_paise=10000),self.c)
        self.assertEqual(r["history"][1]["decision"]["status"],"HOLD")
        self.assertFalse(r["portfolio"]["positions"])

    def test_flat(self):
        self.assertFalse(run(sample(0),self.b,sample(2))["portfolio"]["history"])

    def test_late_depth(self):
        r = run(self.a,self.b,sample(2,depth=1))
        self.assertEqual(r["history"][2]["result"],"LIQUIDITY_VETO")
        self.assertFalse(r["portfolio"]["history"])

    def test_early_depth(self):
        r = run(self.a,sample(1,depth=1),self.c)
        self.assertEqual(r["history"][1]["decision"]["status"],"NO_LIQUID_PAIR")

    def test_veto(self):
        e = run(self.a,self.b,self.c,capital=100)["history"][-1]
        self.assertEqual(e["result"],"STRESS_VETO")
        self.assertGreater(e["proposed_risk"]["stress_loss"],1)
        self.assertEqual(e["portfolio_risk"]["stress_loss"],0)

    def test_ledger_veto(self):
        r = run(self.a,self.b,self.c,capital=1500)
        self.assertEqual(r["history"][-1]["result"],"LOSS_LIMIT")
        self.assertFalse(r["portfolio"]["positions"])

    def test_greeks_reconcile(self):
        r = run(self.a,self.b,self.c,sample(3,102))
        self.assertEqual(len(r["portfolio"]["positions"]),2)
        risk = r["history"][-1]["portfolio_risk"]
        self.assertEqual(len(risk["scenarios"]),9)
        for metric, value in risk["greeks"].items():
            expected = sum((1 if e["action"]=="BUY" else -1)*e["units"]*
                           r["last_chain"][e["key"]][metric]
                           for p in r["portfolio"]["positions"].values() for e in p["entries"])
            self.assertAlmostEqual(value,expected)

    def test_mark_after_veto(self):
        r = run(self.a,self.b,self.c,sample(3,depth=1))
        self.assertEqual(r["portfolio"]["history"][-1]["status"],"MARK")

    def test_bad_windows(self):
        for bad in [sample(1),sample(8),sample(2,volume=1),sample(2,skip=(1,)),
                    sample(2,skip=(1,6)),sample(2,mult=0),replace(self.c,spot_paise=True),
                    replace(self.c,frame=self.c.frame[:-1]),replace(self.c,spot_paise=20000)]:
            with self.subTest(frame=len(bad.frame)), self.assertRaises(MarketDataDenied):
                run(self.a,self.b,bad)

    def test_mixed_expiry(self):
        with self.assertRaises(MarketDataDenied):
            run(self.a,self.b,self.c,master=MASTER.replace(b"12-31",b"12-30",1))

    def test_oi_signed(self):
        data = bytearray(self.c.frame)
        struct.pack_into(">i",data,52,-1)
        with self.assertRaises(MarketDataDenied):
            run(self.a,self.b,replace(self.c,frame=bytes(data)))

    def test_banknifty(self):
        r = run(self.a,self.b,self.c,master=MASTER.replace(b"NIFTY",b"BANKNIFTY"))
        self.assertEqual(r["symbol"],"BANKNIFTY")

    def test_repeat(self):
        def replay():
            return review_chain(MASTER,[self.a,self.b,self.c],capital=100000)
        first = replay()
        self.assertEqual(first,replay())
        json.dumps(first,allow_nan=False)
        body = first["body"]
        self.assertFalse(any(body[k] for k in ("live_trading_authorized","paper_order_authorized",
                                               "strategy_promotion_authorized","broker_orders_transmitted",
                                               "independent_evidence_count")))

    def test_close_reconciles(self):
        from decimal import Decimal
        r = run(self.a,self.b,self.c,sample(3,102),sample(4),sample(5),close_from=4)
        book = r["portfolio"]
        self.assertEqual(len(book["closed"]),2)
        self.assertFalse(book["positions"])
        self.assertEqual(Decimal(book["cash"])-100000,sum(Decimal(t["net"]) for t in book["closed"]))
        self.assertEqual(Decimal(book["fees"]),sum(Decimal(t["fees"]) for t in book["closed"]))
        self.assertEqual(r["history"][-1]["portfolio_risk"]["stress_loss"],0)

    def test_unfilled_exit_retries(self):
        r = run(self.a,self.b,self.c,sample(3,depth=1),sample(4),close_from=3)
        self.assertEqual([e["result"] for e in r["history"][2:]],["OPENED","NO_FILL","CLOSED"])

    def test_evolve_restart(self):
        from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as d:
            def check(depth):
                return review_chain(MASTER,[self.a,self.b,self.c,sample(3,depth=depth)],
                                    close_from=3,capital=100000,observation_store=LearningStore(Path(d)/"db"))
            with self.assertRaises(MarketDataDenied):
                check(1)
            first, second = check(100), check(100)
            self.assertEqual(first["sha256"],second["sha256"])
            self.assertEqual((first["added"],second["added"]),(1,0))
            self.assertFalse(TitanEvolveEngine(LearningStore(Path(d)/"db")).list_active_skills())

    def test_slippage(self):
        def outcome(bps):
            return float(run(self.a,self.b,self.c,sample(3),close_from=3,
                             slippage_bps=bps)["portfolio"]["realized"])
        self.assertLess(outcome(100),outcome(0))

    def test_cumulative_risk(self):
        r = run(self.a,self.b,self.c,sample(3,102))
        last = r["history"][-1]
        self.assertEqual(last["proposed_risk"],last["portfolio_risk"])
        self.assertGreater(last["portfolio_risk"]["stress_loss"],0)
