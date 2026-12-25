from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import sqlite3
import struct
import tempfile
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from nexus_titan.data.kite_readonly import IST, MarketDataDenied, parse_instruments
from nexus_titan.data.kite_stream import OwnerLogin, MinuteFeed, decode_full
from nexus_titan.operations.kite_replay import SyntheticReplay

START = datetime(2026,12,18,10,0,tzinfo=IST)
MASTER = (b"instrument_token,tradingsymbol,name,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"
          b"101,TESTCE,NIFTY,2026-12-31,100,0.05,10,CE,NFO-OPT,NFO\n"
          b"102,TESTPE,NIFTY,2026-12-31,100,0.05,10,PE,NFO-OPT,NFO\n")


def at(sec):
    return START + timedelta(seconds=sec)


def packet(sec, price=10000, volume=None, token=101):
    b = bytearray(184)
    for pos, val in [(0,token),(4,price),(16,100+sec if volume is None else volume),
                     (44,int(at(sec).timestamp())),(60,int(at(sec).timestamp())),
                     (64,40),(68,price-5),(124,25),(128,price+5)]:
        struct.pack_into(">I", b, pos, val)
    return struct.pack(">HH",1,184)+bytes(b)


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.t = 0
        self.login = OwnerLogin("testkey","owner",clock=lambda:self.t)
        redirect = parse_qs(urlsplit(self.login.begin()).query)["redirect_params"][0]
        self.params = [("state",parse_qs(redirect)["state"][0]),("status","success"),("request_token","test")]
        self.sdk = Mock(api_key="testkey")
        self.sdk.generate_session.return_value = dict(access_token="stub",user_id="me")

    def finish(self, owner="owner"):
        return self.login.finish(owner,self.params,sdk=self.sdk,secret="stub",expected_user="me")

    def test_one_time(self):
        self.assertEqual(self.finish(),"stub")
        self.assertRaises(MarketDataDenied,self.finish)
        self.sdk.generate_session.assert_called_once()

    def test_expiry(self):
        self.t = 180
        self.assertRaises(MarketDataDenied,self.finish)
        self.sdk.generate_session.assert_not_called()

    def test_wrong_owner_or_duplicates(self):
        self.assertRaises(MarketDataDenied,self.finish,"other")
        self.params.append(self.params[0])
        self.assertRaises(MarketDataDenied,self.finish)
        self.sdk.generate_session.assert_not_called()

    def test_mismatch_revokes_local_access(self):
        self.sdk.generate_session.return_value["user_id"] = "other"
        self.assertRaises(MarketDataDenied,self.finish)
        self.sdk.set_access_token.assert_called_once_with(None)


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.snap = parse_instruments(MASTER,START.date(),synthetic=True)
        self.feed = MinuteFeed(self.snap,["NFO:TESTCE"])
        self.feed.subscribe(Mock())

    def push(self,s,**kw):
        return self.feed.receive(packet(s,**kw),at(s))

    def test_heartbeat_and_duplicate(self):
        self.assertEqual(self.feed.receive(b"1",at(0)),((),()))
        self.push(1)
        self.assertEqual(self.push(1),((),()))

    def test_candle(self):
        self.push(58)
        self.push(60)
        self.push(67,price=10200)
        self.push(75,price=9900)
        self.push(119,price=10100)
        _, bars = self.push(120)
        token, bar = bars[0]
        self.assertEqual((token,bar.open,bar.high,bar.low,bar.close,bar.volume),(101,100,102,99,101,61))

    def test_gap_discards_partial(self):
        self.push(1)
        self.push(60)
        self.assertEqual(self.push(180)[1],())
        self.assertEqual(self.feed.gaps,1)

    def test_malformed_packet(self):
        self.assertRaises(MarketDataDenied,self.feed.receive,packet(1)[:-1],at(1))
        self.assertFalse(self.feed.connected)

    def test_order_and_resubscribe(self):
        self.push(5)
        self.assertRaises(MarketDataDenied,self.push,4)
        self.assertRaises(MarketDataDenied,self.push,6)
        sock=Mock()
        self.feed.subscribe(sock)
        self.assertEqual(sock.send.call_count,2)
        self.assertEqual(self.push(7)[1],())

    def test_volume_regression(self):
        self.push(5)
        self.assertRaises(MarketDataDenied,self.push,6,volume=1)

    def test_unknown_subscription(self):
        self.assertRaises(MarketDataDenied,self.push,1,token=102)

    def test_multi(self):
        frame = b"\x00\x02"+packet(2)[2:]+packet(2,token=102)[2:]
        ticks = decode_full(frame,self.snap,at(2))
        self.assertEqual([t.quote.contract.kind for t in ticks],["CE","PE"])


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=tmp.name+"/test.db"
        self.db=self.open()

    def open(self,capital=100000):
        return SyntheticReplay(self.path,MASTER,START.date(),"NFO:TESTCE",capital)

    def action(self,s,side="BUY",n=30,price=10000,eid=None):
        return self.db.append(eid or str(s),packet(s,price),at(s),at(s-1),side,n,stop_paise=9000)

    def test_recover_and_close(self):
        first=self.action(1)
        self.assertEqual(first["held"],20)
        self.db=self.open()
        self.assertEqual(self.db.report(),first)
        self.assertEqual(self.action(1),first)
        self.action(2,"SELL",10,10500)
        end=self.action(3,"SELL",10,11000)
        self.assertEqual(end["held"],0)
        self.assertEqual(Decimal(end["cash"]),100000+Decimal(end["realized"]))
        self.assertEqual(Decimal(end["realized"]),148-Decimal(end["fees"]))
        self.assertEqual(end["broker_orders_transmitted"],0)

    def test_oversell_and_pyramid(self):
        self.assertEqual(self.action(1,"SELL")["held"],0)
        self.action(2)
        self.assertEqual(self.action(3)["outcomes"][-1][1],"VETOED")
        self.assertEqual(self.action(4,"SELL",30)["held"],20)

    def test_risk_denial(self):
        self.assertEqual(self.action(1,n=5000)["outcomes"][0][1],"VETOED")

    def test_duplicate_or_conflict(self):
        first=self.action(1)
        self.assertRaises(MarketDataDenied,self.action,1,eid="again")
        self.assertRaises(MarketDataDenied,self.action,2,eid="1")
        self.assertEqual(first,self.db.report())

    def test_master_pin(self):
        self.assertRaises(MarketDataDenied,self.open,50000)

    def test_corruption(self):
        self.action(1)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("delete from replay_events")
        self.assertRaises(MarketDataDenied,self.db.report)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        from nexus_titan.data.kite_stream import StreamReader
        snap = parse_instruments(MASTER,START.date(),synthetic=True)
        self.reader = StreamReader(MinuteFeed(snap,["NFO:TESTCE"]))
        self.socket = Mock()
        self.reader.attach(self.socket)

    def test_heartbeat_never_refreshes(self):
        self.socket.recv.side_effect = [packet(1),b"1"]
        self.reader.read(lambda:at(1))
        self.assertEqual(self.reader.stale_tokens(at(1)),())
        self.reader.read(lambda:at(10))
        self.assertEqual(self.reader.stale_tokens(at(10)),(101,))

    def test_disconnection(self):
        self.socket.recv.side_effect = TimeoutError()
        self.assertRaises(MarketDataDenied,self.reader.read,lambda:at(1))
        self.assertEqual(self.reader.retry_delay(),2)
        self.socket.close.assert_called_once()
        self.assertEqual(self.reader.stale_tokens(at(1)),(101,))

    def test_private_text_blocked(self):
        self.socket.recv.return_value = '{"type":"order","data":"private"}'
        self.assertRaises(MarketDataDenied,self.reader.read,lambda:at(1))
        self.assertIsNone(self.reader.socket)

    def test_reattach(self):
        new = Mock()
        self.reader.attach(new)
        self.socket.close.assert_called_once()
        self.assertEqual(new.send.call_count,2)
        self.assertEqual(self.reader.feed.gaps,1)
