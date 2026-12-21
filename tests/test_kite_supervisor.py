from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from test_kite_portfolio import MASTER, START, CE, at, frame, signal
from nexus_titan.data import kite_owner_probe as owner
from nexus_titan.data.kite_readonly import MarketDataDenied
from nexus_titan.operations.kite_portfolio import SyntheticPortfolio
from nexus_titan.operations.kite_supervisor import GuardedPortfolio


class Controls(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"book.db"
        self.db = self.open()

    def open(self):
        return GuardedPortfolio(self.path, MASTER, START.date(), 100000)

    def tick(self, n, token=101, price=10000, qty=20, **kwargs):
        return self.db.tick(str(n), at(n), frame(n, token, price, qty), **kwargs)

    def enter(self):
        self.tick(1, **signal())
        self.assertEqual(self.tick(2)["positions"][CE]["units"],20)

    def test_cancel_pending(self):
        self.tick(1, **signal())
        r = self.db.halt("stop", at(1))
        self.assertEqual(r["state"], "HALTED")
        self.assertFalse(r["pending"])
        self.assertFalse(self.tick(2)["positions"])

    def test_partial_and_reopen(self):
        self.enter()
        stop = self.db.halt("stop", at(2))
        self.assertEqual(stop["state"],"DRAINING")
        self.assertEqual(self.tick(3,qty=10)["positions"][CE]["units"],10)
        self.db = self.open()
        self.assertEqual(self.db.snapshot()["open_units"],{CE:10})
        r = self.tick(4, **signal())
        self.assertEqual(r["state"],"HALTED")
        self.assertEqual(r["closed"][0]["exit_reason"],"EMERGENCY")
        self.assertEqual(Decimal(r["cash"]),100000+Decimal(r["realized"]))
        self.assertFalse(self.tick(5,**signal())["pending"])

    def test_no_liquidity(self):
        self.enter()
        self.db.halt("stop",at(2))
        self.assertEqual(self.tick(3,qty=0)["state"],"DRAINING")
        self.assertEqual(self.tick(4)["state"],"HALTED")

    def test_no_same_tick_exit(self):
        self.enter()
        self.db.halt("stop",at(3))
        self.assertEqual(self.tick(3)["state"],"DRAINING")
        self.assertEqual(self.tick(4)["state"],"HALTED")

    def test_two_positions(self):
        self.enter()
        self.tick(3,102,**signal())
        self.tick(4,102)
        r = self.db.halt("stop",at(4))
        self.assertEqual(len(r["positions"]),2)
        self.assertEqual(self.tick(5)["state"],"DRAINING")
        self.assertEqual(self.tick(6,102)["state"],"HALTED")

    def test_stale_heartbeat(self):
        self.enter()
        r = self.db.heartbeat("watchdog",at(8))
        self.assertIsNone(r["equity"])
        self.assertEqual(r["reason"],"STALE_FEED")
        self.assertEqual(self.tick(9)["state"],"HALTED")

    def test_silent_pending(self):
        self.tick(1, **signal())
        self.assertEqual(self.db.heartbeat("watchdog",at(7))["state"],"HALTED")

    def test_gap_on_return(self):
        self.enter()
        self.assertEqual(self.tick(8)["state"],"DRAINING")
        self.assertEqual(self.tick(9)["reason"],"STALE_FEED")

    def test_losing_streak(self):
        for n in (1,5,9):
            self.tick(n,**signal())
            self.tick(n+1)
            self.tick(n+2,price=9300)
            self.tick(n+3,price=9200)
        self.assertEqual(self.db.snapshot()["reason"],"LOSS_STREAK")

    def test_daily_limit(self):
        self.enter()
        self.tick(3,102,**signal())
        self.tick(4,102)
        self.tick(5,price=1500)
        self.assertEqual(self.tick(6,102,price=1500)["reason"],"DAILY_LOSS")

    def test_concurrent_stop(self):
        self.enter()
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: self.db.halt("stop",at(2)),range(4)))
        self.assertEqual(len({r["tip"] for r in results}),1)
        self.assertEqual(len(self.open().report()["history"]),3)

    def test_conflicting_id(self):
        self.db.halt("once",at(1))
        self.assertRaises(MarketDataDenied,self.db.heartbeat,"once",at(2))

    def test_no_downgrade(self):
        self.assertRaises(MarketDataDenied,SyntheticPortfolio,self.path,MASTER,START.date(),100000)

    def test_tamper(self):
        self.db.halt("stop",at(1))
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("DELETE FROM portfolio_log")
        self.assertRaises(MarketDataDenied,self.open)

    def test_snapshot(self):
        self.enter()
        r = self.db.snapshot()
        self.assertNotIn("history",r)
        self.assertNotIn("revision",json.dumps(r))
        self.assertTrue(r["synthetic"])
        self.assertFalse(any(r[k] for k in ("broker_orders_transmitted","live_trading_authorized",
                         "paper_order_authorized","strategy_promotion_authorized")))


class OwnerCheck(TestCase):
    def setUp(self):
        self.probe = owner.OwnerPairProbe("dummy","owner","expected",["a","b"])

    def start(self):
        url = self.probe.begin(authorized=True)
        state = parse_qs(parse_qs(urlsplit(url).query)["redirect_params"][0])["state"][0]
        return [("status","success"),("state",state),("request_token","dummy")]

    def test_not_enabled(self):
        self.assertRaises(MarketDataDenied,self.probe.begin)
        self.assertRaises(MarketDataDenied,self.probe.finish,"owner",[],secret="dummy",authorized=True)

    def test_wrong_owner_no_exchange(self):
        pairs = self.start()
        with patch.object(owner,"HTTPSConnection") as conn:
            self.assertRaises(MarketDataDenied,self.probe.finish,"other",pairs,secret="fake",authorized=True)
            conn.assert_not_called()

    def test_duplicate_state(self):
        pairs = self.start()
        with patch.object(owner,"HTTPSConnection") as conn:
            self.assertRaises(MarketDataDenied,self.probe.finish,"owner",pairs+[pairs[1]],secret="fake",authorized=True)
            conn.assert_not_called()

    def test_exchange_and_cleanup(self):
        with patch.object(owner,"HTTPSConnection") as conn, patch.object(owner,"probe_pair") as pair:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"status":"success","data":{"user_id":"expected","access_token":"stub"}}'
            pair.return_value = {"status":"PAIR_OBSERVED"}
            pairs = self.start()
            self.assertEqual(self.probe.finish("owner",pairs,secret="fake",authorized=True),pair.return_value)
            self.assertIsNone(pair.call_args.args[0]._client)
            req = conn.return_value.request.call_args
            self.assertEqual(req.args,("POST","/session/token"))
            self.assertNotIn("fake",req.kwargs["body"])
            self.assertRaises(MarketDataDenied,self.probe.finish,"owner",pairs,secret="fake",authorized=True)
            conn.return_value.close.assert_called_once()

    def test_redirect(self):
        with patch.object(owner,"HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 302
            self.assertRaises(MarketDataDenied,self.probe.finish,"owner",self.start(),secret="fake",authorized=True)
            response.read.assert_not_called()

    def test_socket_trace(self):
        ws = Mock()
        ws.isEnabledForTrace.return_value = True
        with patch.dict("sys.modules",websocket=ws):
            self.assertRaises(MarketDataDenied,owner._connect,"test","token")
            ws.create_connection.assert_not_called()

    def test_socket_endpoint(self):
        ws = Mock()
        ws.isEnabledForTrace.return_value = False
        ws.create_connection.return_value.getstatus.return_value = 101
        with patch.dict("sys.modules",websocket=ws):
            owner._connect("test","token")
        args = ws.create_connection.call_args
        self.assertEqual(urlsplit(args.args[0]).hostname,"ws.kite.trade")
        self.assertEqual(args.kwargs["redirect_limit"],0)

    def test_callback_rest_and_stream(self):
        from nexus_titan.data.kite_readonly import parse_instruments, KiteReadOnlyClient
        from nexus_titan.data.kite_stream import decode_full
        from nexus_titan.data.kite_session import DataSession
        master = parse_instruments(MASTER.replace(b"BANKNIFTY",b"NIFTY"),START.date(),synthetic=False)
        self.probe = owner.OwnerPairProbe("dummy","owner","expected",[CE,"NFO:TESTPE"])
        def paired(n):
            return b"\x00\x02"+frame(n,101,10000,20)[2:]+frame(n,102,10000,20)[2:]
        quotes = tuple(t.quote for t in decode_full(paired(0),master,at(0)))
        socket = Mock()
        socket.recv.side_effect = [paired(1),paired(2)]
        session = DataSession("dummy",clock=lambda:at(2))
        with patch.object(owner,"HTTPSConnection") as conn, patch.object(owner,"_connect",return_value=socket), \
             patch.object(owner,"DataSession",return_value=session), \
             patch.object(KiteReadOnlyClient,"instruments",return_value=master), \
             patch.object(KiteReadOnlyClient,"quotes",return_value=quotes):
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"status":"success","data":{"user_id":"expected","access_token":"stub"}}'
            result = self.probe.finish("owner",self.start(),secret="fake",authorized=True)
        self.assertEqual(result["status"],"PAIR_OBSERVED")
        self.assertEqual(result["min_updates"],2)
        self.assertEqual(socket.send.call_count,2)
        socket.close.assert_called_once()
        self.assertIsNone(session._client)
