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
        with self.assertRaises(TimeoutError):
            self.capture([packet(101,7),packet(101,6),TimeoutError()])
        self.assertEqual(self.latest[101].traded,at(7))
        self.assertEqual(self.events[-1]["gap"],"BOTH_NIFTY_CE")

    def test_recover_each_leg(self):
        for key in self.mapping:
            self.setUp()
            result=self.capture(stream(0)[:4]+[packet(key,0)]+stream(1))
            self.assertEqual(result["received"],at(3).isoformat())
            self.assertEqual(self.events[0]["stage"],"REGRESSION")

    def test_reconnect_on_third(self):
        with self.assertRaises(TimeoutError):
            self.capture([packet(202,i) for i in (3,2,1,0)])
        self.assertEqual(self.report["gap"],"BOTH_BANKNIFTY_PE")
        self.assertEqual(self.latest[202].traded,at(3))

    def test_repeated_fault_requires_two_new_confirmations(self):
        bad = packet(202,0)
        snap = self.capture(stream(0)[:4]+[bad]*10+stream(1)[:4]+[packet(202,1)]*5+stream(2))
        self.assertEqual(snap["received"],at(4).isoformat())
        self.assertEqual(len(self.events),2)

    def test_same_fault_resets_other_legs(self):
        bad = packet(202,0)
        snap = self.capture(stream(0)[:4]+[bad]*4+stream(1)[:3]+[bad]+stream(2))
        self.assertEqual(snap["received"],at(4).isoformat())
        self.assertEqual(len(self.events),1)
        self.assertEqual(self.events[0]["delta"],dict(source="WS",seconds=-1,volume=-1))

    def test_rest_atomic_retry(self):
        from unittest.mock import patch
        pairs = list(dict.fromkeys(self.mapping.values()))
        raw = baseline(1)
        raw["data"]["NSE_FNO"]["102"]["volume"] = 99
        with patch.object(m.feed,"_read",side_effect=[raw,baseline(2)]):
            got=m.baseline("123","fixture",pairs,self.latest,lambda:at(2),lambda n:None,
                           self.events.append,{},retry=True)
        self.assertEqual(self.events[0]["gap"],"VOLUME_NIFTY_PE")
        self.assertEqual(self.events[0]["delta"],dict(source="REST",seconds=1,volume=-1))
        self.assertTrue(all(t.volume==102 for t in got.values()))
        self.assertTrue(all(t.volume==100 for t in self.latest.values()))

    def test_rest_exhaustion(self):
        from unittest.mock import patch
        pairs = list(dict.fromkeys(self.mapping.values()))
        raw = baseline(1)
        raw["data"]["NSE_FNO"]["102"]["volume"] = 99
        with patch.object(m.feed,"_read",return_value=raw) as read, self.assertRaises(ValueError):
            m.baseline("123","fixture",pairs,self.latest,lambda:at(2),lambda n:None,
                       self.events.append,self.report,retry=True)
        self.assertEqual(read.call_count,6)
        self.assertEqual(self.report["stage"],"REGRESSION")

    def test_duplicate_does_not_advance(self):
        snap=self.capture(stream(0)[:4]*3+stream(1))
        self.assertEqual(snap["received"],at(2).isoformat())
        self.assertEqual(self.ws.recv.call_count,16)

    def test_watermark_axes(self):
        for volume,second,label in [(100,2,"VOLUME"),(102,0,"TIME")]:
            self.setUp()
            raw=bytearray(packet(202,second))
            raw[22:26]=volume.to_bytes(4,"little")
            self.capture([packet(202,1),bytes(raw)]+stream(2),start=2)
            self.assertEqual(self.events[-1]["gap"],label+"_BANKNIFTY_PE")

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

    def test_legacy_regression(self):
        from nexus_titan.operations import dhan_pulse
        for i in range(1,70):
            self.j.observe(sample(i,rising=()))
        self.j.finish(dict(status="BLOCKED",stage="REGRESSION",retries=1,gap="AGE_BANKNIFTY_PE"))
        row=w.read(self.root,True)
        w.check_retry(self.root,row)
        x=dhan_pulse.project(row,False,False,at(140))
        self.assertEqual((x["cause"],x["gap"]),("REGRESSION","AGE_BANKNIFTY_PE"))

    def test_regression_pause_replay(self):
        for i in range(1,4):
            self.j.observe(sample(i))
        self.j.publish(dict(stage="REGRESSION",gap="TIME_NIFTY_PE"))
        self.j.observe(sample(4))
        self.j.finish(dict(status="BLOCKED",stage="REGRESSION",retries=2))
        row=w.read(self.root,True)
        self.assertEqual(row["scores"]["depth"]["calls"],0)
        self.assertEqual(row["cash"],w.m.INITIAL)

    def test_delta_replay(self):
        self.j.observe(sample(1))
        self.j.publish(dict(stage="REST_WAIT",gap="VOLUME_NIFTY_PE",
                            delta=dict(source="REST",seconds=1,volume=-9)))
        self.j.finish(dict(status="BLOCKED",stage="REGRESSION",retries=2))
        self.assertEqual(w.read(self.root, True)["samples"],1)

    def test_bad_delta(self):
        for value in (True,0,1,-2**32):
            self.assertRaises(ValueError,w.gap_fields,dict(stage="REGRESSION",gap="VOLUME_NIFTY_CE",
                              delta=dict(source="WS",seconds=0,volume=value)))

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


class Reconnect(TestCase):
    def test_repeated_regression_reauthenticates(self):
        from unittest.mock import patch
        profile = dict(dhanClientId="123",tokenValidity="22/12/2026 09:00",
                       dataPlan="Active",dataValidity="2027-01-01")
        a,b = Mock(),Mock()
        a.recv.side_effect = [packet(202,i) for i in (3,2,1,0)]
        b.recv.side_effect = stream(4)+[KeyboardInterrupt()]
        with TemporaryDirectory() as directory, patch.object(m.feed,"_read",side_effect=[
                profile,MASTER,baseline(0),profile,baseline(4)]) as read, patch.object(
                m.feed,"_socket",side_effect=[a,b]):
            w.worker(Path(directory),"123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),
                     clock=lambda:at(4+(b.recv.call_count+3)//4), pause=lambda n:None)
            r=w.read(Path(directory),True)
            self.assertEqual((r["samples"],r["retries"],r["broker_orders_transmitted"]),(2,1,0))
            self.assertEqual([c.args[0] for c in read.call_args_list],["profile","master","quote","profile","quote"])
            a.close.assert_called_once()
            b.close.assert_called_once()
