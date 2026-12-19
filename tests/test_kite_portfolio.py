from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import sqlite3
import struct
import tempfile
import unittest

from nexus_titan.data.kite_readonly import IST, MarketDataDenied
from nexus_titan.intelligence.consensus import SignalProposal
from nexus_titan.operations.kite_portfolio import SyntheticPortfolio

START = datetime(2026,12,18,10,tzinfo=IST)
MASTER = (b"instrument_token,tradingsymbol,name,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"
          b"101,TESTCE,NIFTY,2026-12-31,100,0.05,10,CE,NFO-OPT,NFO\n"
          b"102,TESTPE,BANKNIFTY,2026-12-31,100,0.05,10,PE,NFO-OPT,NFO\n")
CE,PE = "NFO:TESTCE","NFO:TESTPE"


def at(n):
    return START + timedelta(seconds=n)


def frame(n, token, price, qty):
    b=bytearray(184)
    for i,v in [(0,token),(4,price),(16,100+n),(44,int(at(n).timestamp())),
                (60,int(at(n).timestamp())),(64,qty),(68,price-5),(124,qty),(128,price+5)]:
        struct.pack_into(">I",b,i,v)
    return struct.pack(">HH",1,184)+b


def signal(action="BUY",ref="depth",units=20):
    return dict(votes=[SignalProposal("trend","BUY","fixture","bars","break"),
                       SignalProposal("liquidity",action,"fixture",ref,"spread")],
                stop=9500,target=10500,limit=10100,units=units,regime="trend",revision="a"*64)


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=tmp.name+"/book.sqlite"
        self.db=self.open()

    def open(self, capital=100000):
        return SyntheticPortfolio(self.path,MASTER,START.date(),capital)

    def tick(self,n,token=101,price=10000,qty=20,eid=None,**kwargs):
        return self.db.tick(eid or str(n),at(n),frame(n,token,price,qty),**kwargs)

    def status(self,*args,**kwargs):
        return self.tick(*args,**kwargs)["history"][-1]["status"]

    def test_shared_cash_two_contracts(self):
        self.assertEqual(self.status(1,**signal()),"PENDING")
        self.assertEqual(self.status(2),"OPEN")
        self.assertEqual(self.status(3,102,**signal()),"PENDING")
        both=self.tick(4,102)
        self.assertEqual(set(both["positions"]),{CE,PE})
        self.assertEqual(Decimal(both["cash"])+sum(Decimal(v["basis"]) for v in both["positions"].values()),100000)
        self.assertEqual(self.open().report(),both)
        self.assertEqual(self.status(5,price=10600),"TARGET_TRIGGER")
        self.assertEqual(self.status(6,102,9400),"STOP_TRIGGER")
        self.db=self.open()
        self.assertEqual(self.status(7,price=10700),"TARGET_CLOSED")
        final=self.tick(8,102,9200)
        self.assertEqual(final["positions"],{})
        self.assertEqual(Decimal(final["realized"]),-24-Decimal(final["fees"]))
        self.assertEqual(Decimal(final["cash"]),100000+Decimal(final["realized"]))
        self.assertFalse(final["paper_order_authorized"])
        self.assertEqual(final["broker_orders_transmitted"],0)

    def test_conflict_and_duplicate_evidence(self):
        for i,args in enumerate([signal("SELL"),signal("HOLD"),signal(ref="bars")]):
            self.assertEqual(self.status(i,**args),"WAIT FOR CONFIRMATION")

    def test_no_same_tick_fill(self):
        self.assertFalse(self.tick(1,**signal())["positions"])
        self.assertRaises(MarketDataDenied,self.tick,1,eid="another")
        self.assertEqual(self.status(2,price=10200),"WAIT")
        self.assertEqual(self.status(7),"EXPIRED")

    def test_pause_allows_protection(self):
        self.tick(1,**signal())
        self.tick(2)
        self.tick(3,102,**signal())
        self.assertFalse(self.db.pause("pause",at(3))["pending"])
        self.assertEqual(self.status(4,102,**signal()),"STALE_OR_PAUSED")
        self.assertEqual(self.status(5,price=9300),"STOP_TRIGGER")
        self.assertEqual(self.status(6,price=9000),"STOP_CLOSED")

    def test_partial_exit_stays_latched(self):
        self.tick(1,**signal())
        self.tick(2)
        self.tick(3,price=9400)
        self.assertEqual(self.status(4,qty=0),"WAIT_EXIT")
        self.assertEqual(self.status(5,qty=10),"PARTIAL_EXIT")
        self.assertEqual(self.status(6),"STOP_CLOSED")

    def test_partial_entry(self):
        self.tick(1,**signal())
        self.assertEqual(self.status(2,qty=10),"PARTIAL_CANCEL_REMAINDER")
        self.assertEqual(self.tick(3)["positions"][CE]["units"],10)

    def test_cancel_parent(self):
        self.tick(1,**signal())
        self.assertRaises(MarketDataDenied,self.db.cancel,"x",at(2),CE,"old")
        self.db.cancel("x",at(2),CE,"1")
        self.assertFalse(self.tick(3)["positions"])

    def test_size(self):
        self.assertEqual(self.status(1,**signal(units=2000)),"SIZE_VETO")

    def test_stale_mark_denies_entry(self):
        self.tick(1,**signal())
        self.tick(2)
        result=self.tick(9,102,**signal())
        self.assertIsNone(result["equity"])
        self.assertEqual(result["history"][-1]["status"],"STALE_OR_PAUSED")

    def test_concurrent_retry(self):
        with ThreadPoolExecutor(4) as pool:
            results=list(pool.map(lambda _:self.tick(1,**signal()), range(8)))
        self.assertEqual(len({r["tip"] for r in results}),1)
        self.assertRaises(MarketDataDenied,self.tick,1,price=10005)
        self.assertEqual(len(self.open().report()["history"]),1)

    def test_corruption(self):
        self.tick(1)
        self.assertRaises(MarketDataDenied,self.open,99999)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("DELETE FROM portfolio_log")
        self.assertRaises(MarketDataDenied,self.open)

    def test_bad_terms_rollback(self):
        for field,v in [("stop",9501),("target",9990),("units",1),("revision",""),("bps",True)]:
            self.assertRaises(MarketDataDenied,self.tick,1,**dict(signal(),**{field:v}))
        self.assertFalse(self.db.report()["history"])

    def test_distinct_strategy_scores(self):
        for i,token,rev,exit_price in [(1,101,"a",10600),(5,102,"b",9400)]:
            self.tick(i,token,**dict(signal(),revision=rev*64))
            self.tick(i+1,token)
            self.tick(i+2,token,exit_price)
            end=self.tick(i+3,token,exit_price)
        scores=end["strategy_scores"]
        self.assertEqual(scores["a"*64]["wins"],1)
        self.assertIsNone(scores["a"*64]["profit_factor"])
        self.assertEqual(scores["b"*64]["losses"],1)
        self.assertEqual(sum(Decimal(x["net"]) for x in scores.values()),Decimal(end["realized"]))
        self.assertEqual(sum(Decimal(x["fees"]) for x in end["closed"]),Decimal(end["fees"]))
        self.assertEqual(self.open().report(),end)

    def test_cross_contract_expiry(self):
        self.tick(1,**signal())
        r=self.tick(8,102)
        self.assertEqual(r["history"][-1]["expired"],[CE])
        self.assertEqual(self.status(9,**signal()),"PENDING")

    def test_fill_veto_on_stale_other_contract(self):
        self.tick(1,**signal())
        self.tick(2)
        self.tick(6,102,**signal())
        self.assertEqual(self.status(8,102),"STALE_OR_PAUSED")
        self.assertEqual(set(self.db.report()["positions"]),{CE})

    def test_three_losing_trades_lock(self):
        for n in (1,5,9):
            self.tick(n,**signal())
            self.tick(n+1)
            self.tick(n+2,price=9300)
            self.tick(n+3,price=9200)
        self.assertEqual(self.status(13,**signal()),"RISK REJECTED")

    def fixture(self,prices=(9800,9900,10000),qty=20,tokens=(101,101,101)):
        from nexus_titan.operations.kite_agent_fixture import replay_signal
        obs=[(frame(i,tokens[i],price,qty),at(i)) for i,price in enumerate(prices)]
        return replay_signal(self.db,"trial",obs,units=20,stop=9500,target=10500,limit=10100)

    def test_fixture_end_to_end(self):
        self.assertEqual(self.fixture()["pending"],{CE:"trial"})
        self.assertEqual(self.status(3),"OPEN")
        self.assertEqual(self.status(4,price=10600),"TARGET_TRIGGER")
        final=self.tick(5,price=10700)
        self.assertEqual(len(final["strategy_scores"]),1)
        self.assertFalse(final["strategy_promotion_authorized"])

    def test_fixture_liquidity_hold(self):
        self.assertFalse(self.fixture(qty=10)["pending"])

    def test_fixture_trend_hold(self):
        self.assertFalse(self.fixture(prices=(10100,10050,10000))["pending"])

    def test_fixture_mixed_contract(self):
        self.assertRaises(MarketDataDenied,self.fixture,tokens=(101,102,101))
        self.assertFalse(self.db.report()["history"])
