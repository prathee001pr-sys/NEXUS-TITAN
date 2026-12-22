from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from test_dhan_monitor import at, baseline, stream, MASTER, packet
from test_dhan_session_watch import sample
from nexus_titan.operations import dhan_session_watch as w

m = w.m


class GapTests(TestCase):
    def setUp(self):
        pairs = [m.nearest(MASTER, at(0).date(), k, ref) for k,ref in zip(m.SYMBOLS,(24000,63000))]
        self.mapping = {k:p for p in pairs for k in p.ids}
        self.latest = {k:m.feed.full(packet(k,0),p,at(0)) for k,p in self.mapping.items()}
        self.events = []
        self.report = {}

    def capture(self, packets, start=0):
        self.t = start
        self.ws = Mock()
        items = iter(packets)
        def recv():
            data = next(items)
            if isinstance(data, BaseException):
                raise data
            self.t = max(self.t, int.from_bytes(data[22:26],"little")-100)
            return data
        self.ws.recv.side_effect = recv
        return m.fresh(self.ws,self.mapping,self.latest,lambda:at(self.t),self.report,on_gap=self.events.append)

    def test_gap_recovery_same_socket(self):
        result = self.capture(stream(6))
        self.assertEqual(result["received"],at(8).isoformat())
        self.assertEqual(self.ws.recv.call_count,8)
        self.assertEqual(len(self.events),1)
        self.assertNotIn("gap",self.report)

    def test_delayed_leg(self):
        active = [packet(k,i) for i in range(1,7) for k in (101,102,201)]
        result = self.capture(active+stream(6))
        self.assertEqual(self.events[0]["gap"],"AGE_BANKNIFTY_PE")
        self.assertEqual(result["received"],at(8).isoformat())

    def test_reset_counts(self):
        self.assertRaises(TimeoutError,self.capture,stream(0)[:4]+stream(6)[:4]+[TimeoutError()])
        self.assertEqual(len(self.events),1)

    def test_discard_stale_packet(self):
        self.latest = {k:m.feed.full(packet(k,6),p,at(6)) for k,p in self.mapping.items()}
        self.capture([packet(201,0)]+stream(6),6)
        self.assertEqual(self.events[0]["gap"],"PACKET_BANKNIFTY_CE")
        self.assertEqual(self.ws.recv.call_count,9)

    def test_missing_leg_bounded(self):
        self.assertRaises(TimeoutError,self.capture,[packet(101,i) for i in range(1,33)])
        self.assertEqual(self.t,31)
        self.assertEqual(self.report["stage"],"STALE_GAP")

    def test_unchanged_timestamps(self):
        self.assertRaises(TimeoutError,self.capture,stream(6)[:4]*2+[TimeoutError()])

    def test_foreign_packet(self):
        self.assertRaises(ValueError,self.capture,[packet(999,7)])

    def test_regression(self):
        self.assertRaises(ValueError,self.capture,[packet(101,7),packet(101,6)])

    def test_only_known_gap_labels(self):
        self.assertRaises(ValueError,w.gap_fields,dict(gap="private.fixture"))


class RetryTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.j = w.Journal(self.root)

    def end(self,n=1):
        for i in range(1,n+1):
            self.j.observe(sample(i))
        self.j.publish(dict(stage="STALE_GAP",gap="AGE_BANKNIFTY_PE"))
        self.j.finish(dict(status="BLOCKED",stage="STALE_GAP",retries=2))
        return w.read(self.root)

    def test_owner_case(self):
        row = self.end()
        w.check_retry(self.root,row)
        self.assertEqual(row["samples"],1)

    def test_stop_veto(self):
        row = self.end()
        (self.root/"STOP").touch()
        self.assertRaises(ValueError,w.check_retry,self.root,row)

    def test_no_reset_after_trade(self):
        self.assertRaises(ValueError,w.check_retry,self.root,self.end(8))

    def test_unresolved_position(self):
        self.assertRaises(ValueError,w.check_retry,self.root,self.end(4))

    def test_do_not_trust_changed_cash(self):
        self.assertRaises(ValueError,w.check_retry,self.root,dict(self.end(),cash=0))

    def test_different_reason(self):
        self.assertRaises(ValueError,w.check_retry,self.root,dict(self.end(),stage="MANUAL"))

    def test_clear_signal_on_gap(self):
        for i in (1,2,3):
            self.j.observe(sample(i))
        self.assertIsNotNone(self.j.sim.pending)
        self.j.publish(dict(stage="STALE_GAP",gap="AGE_NIFTY_PE"))
        self.j.observe(sample(4))
        self.assertFalse(self.j.sim.position)
        self.j.finish(dict(status="HALTED",stage="EMERGENCY",retries=0))
        self.assertEqual(w.read(self.root,True)["closed"],0)
