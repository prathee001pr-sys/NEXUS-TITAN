"""Synthetic-only regression scenarios."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import timedelta
from decimal import Decimal

from nexus_titan.data.kite_readonly import MarketDataDenied, parse_instruments
from nexus_titan.data.kite_session import DataSession
from nexus_titan.operations.kite_portfolio import SyntheticPortfolio
from nexus_titan.self_improvement.kite_outcomes import checkpoint_outcomes, TOPIC, LearningStore
from nexus_titan.self_improvement.engine import TitanEvolveEngine
import importlib.util

spec = importlib.util.spec_from_file_location("portfolio_fixtures", Path(__file__).with_name("test_kite_portfolio.py"))
fx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fx)


class Outcomes(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.restart()

    def restart(self):
        self.book = SyntheticPortfolio(self.root/"portfolio.db",fx.MASTER,fx.START.date(),100000)
        self.store = LearningStore(self.root/"learn.db")

    def tick(self,n,price=10000,qty=20,**kw):
        return self.book.tick(str(n),fx.at(n),fx.frame(n,101,price,qty),**kw)

    def start(self,**kw):
        self.tick(1,**dict(fx.signal(),**kw))
        self.tick(2)

    def sync(self):
        return checkpoint_outcomes(self.book,self.store,expected_tip=self.book.report()["tip"])

    def close_trade(self):
        self.start()
        self.tick(3,9400)
        self.tick(4,9300)

    def test_recovery(self):
        self.close_trade()
        self.assertEqual(self.sync()["added"],1)
        self.restart()
        self.assertEqual(self.sync()["existing"],1)
        self.assertEqual(len(self.store.list_learnings(topic=TOPIC)),1)
        self.assertEqual(TitanEvolveEngine(self.store).list_active_skills(),[])
        self.assertEqual(self.sync()["groups"][0]["next_review"],"CHECK_LOSSES")

    def test_growth(self):
        self.close_trade()
        self.sync()
        self.tick(5,**fx.signal())
        self.tick(6)
        self.tick(7,10600)
        self.tick(8,10700)
        r=self.sync()
        self.assertEqual((r["existing"],r["added"]),(1,1))
        self.assertEqual(Decimal(r["groups"][0]["net"]),Decimal(self.book.report()["realized"]))

    def test_concurrent_learning(self):
        self.close_trade()
        with ThreadPoolExecutor(4) as pool:
            results=list(pool.map(lambda _:self.sync(),range(6)))
        self.assertEqual(sum(r["added"] for r in results),1)

    def test_pin_and_open(self):
        previous=self.book.report()["tip"]
        self.start()
        self.assertRaises(MarketDataDenied,checkpoint_outcomes,self.book,self.store,expected_tip=previous)
        self.assertEqual(self.sync()["added"],0)

    def test_partial_then_trail(self):
        self.start(trail=300,partial=10)
        self.assertEqual(self.tick(3,10600)["history"][-1]["status"],"SCALE_TRIGGER")
        self.restart()
        r=self.tick(4,10700)
        self.assertEqual(r["positions"][fx.CE]["units"],10)
        self.assertEqual(self.sync()["closed"],0)
        self.assertEqual(self.tick(5,10900)["positions"][fx.CE]["stop"],10595)
        self.assertEqual(self.tick(6,10550)["history"][-1]["status"],"STOP_TRIGGER")
        r=self.tick(7,10450)
        self.assertEqual(len(r["closed"][0]["fills"]),2)
        self.assertEqual(self.sync()["added"],1)
        self.assertEqual(Decimal(r["realized"]),Decimal(r["cash"])-100000)

    def test_stop_overrides_scale(self):
        self.start(trail=300,partial=10)
        self.tick(3,10600)
        self.assertEqual(self.tick(4,9600)["history"][-1]["status"],"STOP_TRIGGER")
        self.assertEqual(self.tick(5,9500)["closed"][0]["fills"][0]["units"],20)

    def test_bad_exit_terms(self):
        for kw in [dict(partial=10),dict(partial=11,trail=50),dict(trail=12),
                   dict(trail=True),dict(trail=100,partial=20)]:
            self.assertRaises(MarketDataDenied,self.start,**kw)
        self.assertFalse(self.book.report()["history"])

    def test_non_decreasing_stop(self):
        self.start(trail=500)
        self.tick(3,10400)
        self.assertEqual(self.tick(4,10200)["positions"][fx.CE]["stop"],9895)


class Recovery(unittest.TestCase):
    def setUp(self):
        self.now=fx.at(1)
        self.s=DataSession("fixture",clock=lambda:self.now)
        login=Mock(key="fixture")
        login.finish.return_value="test"
        self.s.activate(login,"owner",[],sdk=Mock(),secret="fake",expected_user="x",authorized=True)
        master=parse_instruments(fx.MASTER,fx.START.date(),synthetic=False)
        self.sock=Mock()
        self.sock.recv.side_effect=TimeoutError()
        self.s.attach(master,[fx.CE],lambda *args:self.sock)
        self.next=Mock()
        self.next.recv.return_value=fx.frame(1,101,10000,20)
        self.factory=Mock(return_value=self.next)
        self.waits=[]

    def read(self,**kw):
        return self.s.read_recovering(self.factory,sleeper=self.waits.append,**kw)

    def test_resubscribe(self):
        ticks,bars=self.read()
        self.assertEqual((len(ticks),bars),(1,()))
        self.assertEqual(self.waits,[1])
        self.assertEqual(self.next.send.call_count,2)
        self.sock.close.assert_called_once()

    def test_invalid_frame_never_retries(self):
        self.sock.recv.side_effect=None
        self.sock.recv.return_value=b"bad"
        self.assertRaises(MarketDataDenied,self.read)
        self.factory.assert_not_called()
        self.assertIsNone(self.s._client)

    def test_bounded(self):
        self.factory.side_effect=ConnectionResetError()
        self.assertRaises(MarketDataDenied,self.read)
        self.assertEqual(self.waits,[1,2,4])
        self.assertIsNone(self.s._client)

    def test_expired_during_backoff(self):
        def advance(seconds):
            self.now+=timedelta(days=1)
        self.assertRaises(MarketDataDenied,self.s.read_recovering,self.factory,sleeper=advance)
        self.factory.assert_not_called()

    def test_deny_disabled_retry(self):
        self.assertRaises(MarketDataDenied,self.read,retries=0)
        self.assertFalse(self.waits)


class InterruptedBridge(unittest.TestCase):
    def test_crash_after_close(self):
        from nexus_titan.self_improvement.kite_outcomes import OutcomeRecorder
        from unittest.mock import patch
        with TemporaryDirectory() as temp:
            db=Path(temp)/"replay.db"
            store=LearningStore(Path(temp)/"learning.db")
            book=SyntheticPortfolio(db,fx.MASTER,fx.START.date(),100000)
            recorder=OutcomeRecorder(book,store)
            for n,price in [(1,10000),(2,10000),(3,9400)]:
                recorder.tick(str(n),fx.at(n),fx.frame(n,101,price,20),**(fx.signal() if n==1 else {}))
            with patch.object(store,"add_learnings_once",side_effect=OSError("interrupted")):
                self.assertRaises(OSError,recorder.tick,"4",fx.at(4),fx.frame(4,101,9200,20))
            self.assertEqual(len(book.report()["closed"]),1)
            restored=OutcomeRecorder(SyntheticPortfolio(db,fx.MASTER,fx.START.date(),100000),store)
            self.assertEqual(restored.latest["added"],1)
            self.assertEqual(restored.recover()["added"],0)
