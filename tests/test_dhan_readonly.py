from datetime import date,datetime,timedelta
from decimal import Decimal as D
import json
import struct
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock,patch
from urllib.parse import urlsplit

from nexus_titan.data import dhan_readonly as feed
from nexus_titan.data.kite_readonly import IST, MarketDataDenied
from nexus_titan.operations.kite_supervisor import GuardedPortfolio
from test_kite_portfolio import signal

START = datetime(2026,12,21,10,tzinfo=IST)
EXPIRY = date(2026,12,29)
CSV = (b"SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_INSTRUMENT_NAME,SEM_SMST_SECURITY_ID,SEM_CUSTOM_SYMBOL,"
       b"SEM_EXPIRY_DATE,SEM_STRIKE_PRICE,SEM_LOT_UNITS,SEM_OPTION_TYPE\n"
       b"NSE,D,OPTIDX,101,NIFTY 29 DEC 24000 CALL,2026-12-29 14:30:00,24000,10.0,CE\n"
       b"NSE,D,OPTIDX,102,NIFTY 29 DEC 24000 PUT,2026-12-29 14:30:00,24000,10.0,PE\n")


def at(n):
    return START+timedelta(seconds=n)


def pair(raw=CSV):
    return feed.resolve(raw,START.date(),"NIFTY",EXPIRY,D(24000))


def packet(i,n,price=100,qty=20):
    raw = bytearray(162)
    struct.pack_into("<BHBIfHIfI",raw,0,8,162,2,i,price,10,int(at(n).timestamp()),price,100+n)
    struct.pack_into("<IIHHff",raw,62,qty,qty,2,2,price-.05,price+.05)
    return bytes(raw)


def quotes():
    return {"status":"success","data":{"NSE_FNO":{str(i):dict(last_price=100,volume=100,
            last_trade_time="2026-12-21 10:00:00",depth=dict(buy=[dict(price=99.95,quantity=20)],
            sell=[dict(price=100.05,quantity=20)])) for i in (101,102)}}}


def exercise(root, stop):
    """Only self-generated Dhan fixtures enter the existing synthetic harness."""
    master = (b"instrument_token,tradingsymbol,name,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"
              b"101,TESTCE,NIFTY,2026-12-29,24000,0.05,10,CE,NFO-OPT,NFO\n"
              b"102,TESTPE,NIFTY,2026-12-29,24000,0.05,10,PE,NFO-OPT,NFO\n")
    contracts = pair()
    def reopen():
        return GuardedPortfolio(root,master,START.date(),100000)
    book = reopen()
    def tick(i,n,price=100,qty=20,entry=False):
        d = feed.full(packet(i,n,price,qty),contracts,at(n))
        buf = bytearray(184)
        stamp = int(d.traded.timestamp())
        for offset,value in ((0,d.token),(4,d.last),(16,d.volume),(44,stamp),(60,stamp),
                             (64,d.buy_qty),(68,d.bid),(124,d.sell_qty),(128,d.ask)):
            struct.pack_into(">I",buf,offset,value)
        book.tick(str(n),at(n),struct.pack(">HH",1,184)+buf,**(signal() if entry else {}))
    tick(101,1,entry=True)
    tick(101,2)
    tick(102,3,entry=True)
    tick(102,4)
    before = book.snapshot()
    if stop == "timeout":
        book.heartbeat("gap",at(10))
    else:
        book.halt("stop",at(4))
    draining = book.snapshot()
    book = reopen()
    if book.snapshot()!=draining:
        raise AssertionError("Checkpoint mismatch")
    n = 11 if stop=="timeout" else 5
    tick(101,n,price=101,qty=10)
    partial = book.snapshot()
    tick(102,n+1,price=98)
    tick(101,n+2,price=99)
    tick(101,n+3,entry=True)
    return [before,draining,partial,reopen().snapshot()]


class PairTests(TestCase):
    def test_compact_master(self):
        self.assertEqual(pair().ids,(101,102))
        self.assertEqual(pair().lot,10)

    def test_missing(self):
        self.assertRaises(MarketDataDenied,pair,CSV.replace(b"102,NIFTY",b"102,NIFTYNXT50"))

    def test_wrong_segment(self):
        self.assertRaises(MarketDataDenied,pair,CSV.replace(b"NSE,D",b"BSE,D"))

    def test_inconsistent_size(self):
        self.assertRaises(MarketDataDenied,pair,CSV.replace(b"10.0,PE",b"20.0,PE"))

    def test_duplicates(self):
        self.assertRaises(MarketDataDenied,pair,CSV+CSV.splitlines(True)[1])
        self.assertRaises(MarketDataDenied,pair,CSV.replace(b"102,",b"101,"))

    def test_expired(self):
        self.assertRaises(MarketDataDenied,feed.resolve,CSV,START.date(),"NIFTY",date(2026,12,1),D(1))

    def test_decode(self):
        q = feed.full(packet(101,1),pair(),at(1))
        self.assertEqual((q.token,q.last,q.bid,q.ask,q.volume),(101,10000,9995,10005,101))

    def test_stale_and_future(self):
        for n in (0,7):
            self.assertRaises(MarketDataDenied,feed.full,packet(101,1),pair(),at(n))

    def test_wrong_token_or_short(self):
        for data in (packet(990,0),packet(101,0)[:-1],b"",packet(101,0,qty=1)):
            self.assertRaises(MarketDataDenied,feed.full,data,pair(),at(0))

    def test_invalid_header(self):
        for off,val in ((0,50),(1,10),(3,1)):
            raw=bytearray(packet(101,0))
            raw[off]=val
            self.assertRaises(MarketDataDenied,feed.full,bytes(raw),pair(),at(0))

    def test_previous_close_ignored(self):
        self.assertIsNone(feed.full(struct.pack("<BHBIfI",6,16,2,101,80,20),pair(),START))

    def test_bad_float(self):
        for px in (float("nan"),float("inf"),-1):
            self.assertRaises(MarketDataDenied,feed.full,packet(101,0,px),pair(),START)

    def test_crossed(self):
        q=quotes()
        q["data"]["NSE_FNO"]["101"]["depth"]["buy"][0]["price"]=110
        self.assertRaises(MarketDataDenied,feed.rest,q,pair(),START)

    def test_mismatched_selection(self):
        q=quotes()
        del q["data"]["NSE_FNO"]["102"]
        self.assertRaises(MarketDataDenied,feed.rest,q,pair(),START)

    def test_emergency(self):
        for stop in ("manual","timeout"):
            with tempfile.TemporaryDirectory() as tmp:
                start,halt,partial,end = exercise(Path(tmp)/"book.db",stop)
                self.assertEqual(len(start["open_units"]),2)
                self.assertEqual(halt["state"],"DRAINING")
                self.assertEqual(sum(partial["open_units"].values()),30)
                self.assertEqual(end["state"],"HALTED")
                self.assertEqual(end["closed_count"],2)
                self.assertFalse(end["pending_count"] or end["open_units"] or end["broker_orders_transmitted"])
                self.assertEqual(D(end["cash"]),100000+D(end["realized"]))


class ProbeTests(TestCase):
    def setUp(self):
        self.profile=dict(dhanClientId="12345",tokenValidity="22/12/2026 09:00",
                          dataPlan="Active",dataValidity="2026-12-30 10:00:00.0")
        self.ws=Mock()
        self.ws.recv.side_effect=[packet(i,n) for n in (1,2) for i in (101,102)]

    def run_probe(self, grant=True):
        with patch.object(feed,"_read",side_effect=[self.profile,CSV,quotes()]) as read, \
             patch.object(feed,"_socket",return_value=self.ws) as ws:
            self.read,self.connect=read,ws
            return feed.probe("12345","fake.token","NIFTY",EXPIRY,D(24000),
                              authorized=grant,clock=lambda:at(2))

    def test_disabled(self):
        self.assertRaises(MarketDataDenied,self.run_probe,1)
        self.read.assert_not_called()

    def test_valid(self):
        r=self.run_probe()
        self.assertEqual(r["min_updates"],2)
        self.assertFalse(r["broker_orders_transmitted"] or r["paper_order_authorized"])
        self.assertNotIn("12345",str(r))
        self.ws.close.assert_called_once()
        sub=json.loads(self.ws.send.call_args.args[0])
        self.assertEqual(sub["RequestCode"],21)
        self.assertEqual([c["SecurityId"] for c in sub["InstrumentList"]],["101","102"])

    def test_wrong_owner(self):
        self.profile["dhanClientId"]="other"
        self.assertRaises(MarketDataDenied,self.run_probe)
        self.connect.assert_not_called()

    def test_expired_token(self):
        self.profile["tokenValidity"]="21/12/2026 10:00"
        self.assertRaises(MarketDataDenied,self.run_probe)

    def test_inactive_plan(self):
        self.profile["dataPlan"]="Inactive"
        self.assertRaises(MarketDataDenied,self.run_probe)

    def test_missing_leg(self):
        self.ws.recv.side_effect=[packet(101,1),packet(101,2)]
        self.assertRaises(MarketDataDenied,self.run_probe)
        self.ws.close.assert_called_once()

    def test_repeated(self):
        self.ws.recv.side_effect=[packet(101,1),packet(102,1)]*30
        self.assertRaises(MarketDataDenied,self.run_probe)

    def test_reverse(self):
        self.ws.recv.side_effect=[packet(101,2),packet(101,1)]
        self.assertRaises(MarketDataDenied,self.run_probe)

    def test_failure_redaction(self):
        self.ws.recv.side_effect=RuntimeError("fake.token")
        with self.assertRaisesRegex(MarketDataDenied,"^Dhan check failed at stream$"):
            self.run_probe()
        self.ws.close.assert_called_once()

    def test_no_order_route(self):
        with patch.object(feed,"HTTPSConnection") as conn:
            self.assertRaises(MarketDataDenied,feed._read,"orders")
            conn.assert_not_called()

    def test_header_isolation(self):
        with patch.object(feed,"HTTPSConnection") as conn:
            resp=conn.return_value.getresponse.return_value
            resp.status=200
            resp.read.return_value=b"csv"
            feed._read("master","12345","fake.token")
            self.assertEqual(conn.return_value.request.call_args.kwargs["headers"],{})
            resp.status=302
            self.assertRaises(MarketDataDenied,feed._read,"profile","12345","fake.token")

    def test_no_trace(self):
        ws=Mock()
        ws.isEnabledForTrace.return_value=True
        with patch.dict("sys.modules",websocket=ws):
            self.assertRaises(MarketDataDenied,feed._socket,"12345","dummy")
            ws.create_connection.assert_not_called()

    def test_wss(self):
        ws=Mock()
        ws.isEnabledForTrace.return_value=False
        ws.create_connection.return_value.getstatus.return_value=101
        with patch.dict("sys.modules",websocket=ws):
            feed._socket("12345","dummy")
        args=ws.create_connection.call_args
        self.assertEqual(urlsplit(args.args[0]).hostname,"api-feed.dhan.co")
        self.assertEqual(args.kwargs["redirect_limit"],0)

    def test_reconnect_needs_new_pair(self):
        self.ws.recv.side_effect=[packet(101,1),packet(102,1),ConnectionResetError(),
                                  packet(101,1),packet(102,1),packet(101,2),packet(102,2)]
        self.assertRaises(MarketDataDenied,self.run_probe)
        self.assertEqual(self.ws.close.call_count,2)

    def test_one_retry(self):
        self.ws.recv.side_effect=[TimeoutError(),packet(101,1),packet(102,1),packet(101,2),packet(102,2)]
        self.assertEqual(self.run_probe()["reconnects"],1)
        self.assertEqual(self.connect.call_count,2)

    def test_bounded(self):
        self.ws.recv.side_effect=TimeoutError()
        self.assertRaises(MarketDataDenied,self.run_probe)
        self.assertEqual(self.connect.call_count,2)
