from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime,timedelta
from decimal import Decimal as D
from pathlib import Path
import sqlite3
import struct
import tempfile
import unittest

from nexus_titan.data.kite_readonly import IST,MarketDataDenied
from nexus_titan.operations.kite_baskets import BasketReplay, SHAPES
from nexus_titan.self_improvement.engine import LearningStore

T=datetime(2026,12,18,10,tzinfo=IST)
DAY=T.date()
MASTER=("instrument_token,tradingsymbol,name,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"+
        "".join(f"{i},{k}{strike},NIFTY,2026-12-31,{strike},0.05,10,{k},NFO-OPT,NFO\n"
        for i,(k,strike) in enumerate([("PE",80),("PE",90),("PE",100),("CE",100),
                                        ("CE",110),("CE",120)],1))).encode()
KEYS=["","NFO:PE80","NFO:PE90","NFO:PE100","NFO:CE100","NFO:CE110","NFO:CE120"]
SETS=dict(bull_call=[4,5],bear_call=[4,5],bull_put=[2,3],bear_put=[2,3],
          long_straddle=[3,4],long_strangle=[2,5],iron_condor=[1,2,5,6],iron_fly=[1,3,4,6])


def frame(ids,now,*,qty=10,shift=0,skew=0):
    result=struct.pack(">H",len(ids))
    for i,token in enumerate(ids):
        b=bytearray(184)
        mid=[0,100,300,600,600,300,100][token]+shift
        ts=int(now.timestamp())-(skew if i else 0)
        for pos,value in [(0,token),(4,mid),(16,50),(44,ts),(60,ts),
                          (64,qty if i else 10),(68,mid-5),(124,qty if i else 10),(128,mid+5)]:
            struct.pack_into(">I",b,pos,value)
        result+=struct.pack(">H",184)+bytes(b)
    return result


class Baskets(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"journal.db"
        self.book=self.open()

    def open(self,capital=100000):
        return BasketReplay(MASTER,DAY,capital,database=self.path)

    def event(self,n=1,shape="bull_call",action="OPEN",pid="a",ids=None,
              spots=None,keys=None,lots=1,**kwargs):
        now=T+timedelta(seconds=n)
        parts=SETS[shape]
        params=dict(shape=shape,keys=keys or [KEYS[i] for i in parts],lots=lots) if action=="OPEN" else {}
        return self.book.submit(str(n),action,pid,frame(ids or parts,now,**kwargs),now-timedelta(seconds=1),
                                now,{"NIFTY":10000} if spots is None else spots,**params)

    def test_all_shapes_roundtrip(self):
        self.assertEqual(set(SETS),set(SHAPES))
        for shape in SETS:
            with self.subTest(shape=shape):
                self.book=BasketReplay(MASTER,DAY,100000)
                r=self.event(shape=shape)
                self.assertEqual(r["history"][-1]["status"],"OPENED")
                self.assertGreater(D(r["reserved"]),0)
                c=self.event(2,shape,"CLOSE")
                self.assertEqual(D(c["cash"]),100000-D(c["fees"])-len(SETS[shape]))
                self.assertFalse(c["positions"])
                self.assertEqual(D(c["reserved"]),0)
                self.assertFalse(c["official_margin_verified"])
                self.assertEqual(c["broker_orders_transmitted"],0)

    def test_bull_call_kinks(self):
        r=self.event()
        p=r["positions"]["a"]
        self.assertEqual(D(p["expiry_loss"]),31+D(r["fees"]))
        self.assertEqual(D(p["expiry_profit"]),69-D(r["fees"]))
        self.assertEqual(D(p["breakevens"][0]),100+D(p["expiry_loss"])/10)

    def test_condor(self):
        r=self.event(shape="iron_condor")
        p=r["positions"]["a"]
        self.assertEqual(D(p["expiry_loss"]),62+D(r["fees"]))
        self.assertEqual(D(p["expiry_profit"]),38-D(r["fees"]))
        self.assertEqual(len(p["breakevens"]),2)

    def test_straddle(self):
        p=self.event(shape="long_straddle")["positions"]["a"]
        self.assertIsNone(p["expiry_profit"])
        self.assertEqual(len(p["breakevens"]),2)

    def test_atomic_open(self):
        r=self.event(shape="iron_condor",qty=0)
        self.assertFalse(r["positions"])
        self.assertEqual(D(r["cash"]),100000)
        self.assertEqual(r["history"][-1]["status"],"NO_FILL")

    def test_atomic_close(self):
        r=self.event()
        c=self.event(2,action="CLOSE",qty=0)
        self.assertEqual(c["cash"],r["cash"])
        self.assertEqual(c["positions"],r["positions"])
        self.assertFalse(c["closed"])

    def test_loss_budget(self):
        self.book=BasketReplay(MASTER,DAY,1000)
        self.assertEqual(self.event()["history"][-1]["status"],"LOSS_LIMIT")

    def test_margin_budget(self):
        self.assertEqual(self.event(spots={"NIFTY":10000000})["history"][-1]["status"],"MARGIN_VETO")

    def test_invalid_shapes(self):
        for keys in [[KEYS[4],KEYS[4]],[KEYS[5],KEYS[4]],[KEYS[3],KEYS[5]]]:
            self.assertRaises(MarketDataDenied,self.event,keys=keys)
        self.assertRaises(MarketDataDenied,self.event,lots=True)
        self.assertRaises(MarketDataDenied,self.event,lots=11)
        self.assertFalse(self.book.report()["history"])

    def test_wrong_contract(self):
        for bad in [MASTER.replace(b"CE110,NIFTY",b"CE110,BANKNIFTY"),
                    MASTER.replace(b"110,0.05,10",b"110,0.05,20"),
                    MASTER.replace(b"CE110,NIFTY,2026-12-31",b"CE110,NIFTY,2026-12-30")]:
            self.book=BasketReplay(bad,DAY,100000)
            self.assertRaises(MarketDataDenied,self.event)

    def test_replay(self):
        self.event()
        c=self.event(2,action="CLOSE")
        self.assertEqual(self.open().report(),c)
        self.assertEqual(self.event(),c)
        self.assertRaises(MarketDataDenied,self.event,shift=10)
        self.assertRaises(MarketDataDenied,self.open,100001)

    def test_mark_and_deficit(self):
        self.event()
        r=self.event(2,action="MARK",spots={"NIFTY":10000000})
        self.assertTrue(r["history"][-1]["margin_deficit"])
        self.assertFalse(self.event(3,action="CLOSE")["positions"])

    def test_synchronized_quotes(self):
        for change in [dict(skew=1),dict(ids=[4]),dict(ids=[4,4]),dict(spots={})]:
            self.assertRaises(MarketDataDenied,self.event,**change)
        self.assertFalse(self.book.report()["history"])

    def test_shared_portfolio(self):
        a=self.event()
        self.assertRaises(MarketDataDenied,self.event,2,"bull_put",pid="b")
        b=self.event(2,"bull_put",pid="b",ids=[2,3,4,5])
        self.assertEqual(len(b["positions"]),2)
        self.assertGreater(D(b["reserved"]),D(a["reserved"]))
        self.assertRaises(MarketDataDenied,self.event,3,"bull_call",pid="c",ids=[2,3,4,5])
        self.event(3,action="CLOSE",ids=[2,3,4,5])
        end=self.event(4,"bull_put","CLOSE","b")
        self.assertEqual(D(end["realized"]),D(end["cash"])-100000)

    def test_checkpoint(self):
        store=LearningStore(self.path.with_name("learning.db"))
        a=self.event()
        self.assertEqual(self.book.observe(store,expected_tip=a["tip"]),0)
        c=self.event(2,action="CLOSE")
        self.assertRaises(MarketDataDenied,self.book.observe,store,expected_tip=a["tip"])
        self.assertEqual(self.book.observe(store,expected_tip=c["tip"]),1)
        self.assertEqual(self.open().observe(store,expected_tip=c["tip"]),0)

    def test_concurrent_and_tamper(self):
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(len({r["tip"] for r in pool.map(lambda _:self.event(),range(8))}),1)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("DELETE FROM basket_log")
        self.assertRaises(MarketDataDenied,self.open)

    def test_combined_stress(self):
        self.event()
        r=self.event(2,"bull_put",pid="b",ids=[2,3,4,5])
        group,=r["expiry_stress"]
        self.assertEqual(group["underlying"],"NIFTY")
        self.assertLessEqual(D(group["expiry_loss"]),D(r["standalone_loss_sum"]))
        self.assertTrue({D("90"),D("100"),D("110")} <= {D(x["spot"]) for x in group["points"]})

    def test_distinct_expiries(self):
        mixed=MASTER.replace(b"PE90,NIFTY,2026-12-31",b"PE90,NIFTY,2026-12-30").replace(
            b"PE100,NIFTY,2026-12-31",b"PE100,NIFTY,2026-12-30")
        self.book=BasketReplay(mixed,DAY,100000)
        self.event()
        r=self.event(2,"bull_put",pid="b",ids=[2,3,4,5])
        self.assertEqual(len(r["expiry_stress"]),2)

    def test_loss_guard_after_gap(self):
        self.book=BasketReplay(MASTER,DAY,5000)
        self.event()
        now=T+timedelta(seconds=2)
        data=frame([4],now)+frame([5],now,shift=2100)[2:]
        data=struct.pack(">H",2)+data[2:]
        end=self.book.submit("2","CLOSE","a",data,T+timedelta(seconds=1),now,{"NIFTY":10000})
        self.assertLess(D(end["realized"]),-150)
        self.assertEqual(self.event(3,pid="new")["history"][-1]["status"],"RISK_VETO")

    def test_derived_tail_stress(self):
        for s in SETS:
            self.book=BasketReplay(MASTER,DAY,100000)
            r=self.event(shape=s)
            self.assertEqual(D(r["expiry_stress"][0]["expiry_loss"]),D(r["positions"]["a"]["expiry_loss"]))
