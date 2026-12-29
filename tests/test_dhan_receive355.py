from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
import fcntl
import json

from nexus_titan.operations import dhan_receive355 as x, dhan_monitor as m, dhan_evidence347 as e
from nexus_titan.data import dhan_readonly as feed
from test_dhan_monitor import baseline,stream,at,MASTER
import test_dhan_monitor as fixtures

class Transport(TestCase):
    def reader(self):
        self.ws=Mock()
        self.mod=Mock()
        self.mod.WebSocketTimeoutException=type("Timeout",(Exception,),{})
        self.mod.WebSocketConnectionClosedException=type("Closed",(Exception,),{})
        return feed._BoundedReader(self.ws,self.mod)
    def test_distinct_receive_causes(self):
        r=self.reader()
        for fault,label in ((self.mod.WebSocketTimeoutException("secret"),"SOCKET_TIMEOUT"),
                            (self.mod.WebSocketConnectionClosedException("secret"),"SOCKET_CLOSED"),
                            (ConnectionResetError("secret"),"SOCKET_RESET")):
            self.ws.recv.side_effect=fault
            with self.assertRaises(feed.StreamTransport) as caught:r.recv()
            self.assertEqual(caught.exception.label,label)
            self.assertNotIn("secret",str(caught.exception))
    def test_empty_receive(self):
        r=self.reader();self.ws.recv.return_value=""
        with self.assertRaises(feed.StreamTransport) as caught:r.recv()
        self.assertEqual(caught.exception.label,"SOCKET_CLOSED")
    def test_subscribe_timeout_sanitized(self):
        r=self.reader();self.ws.send.side_effect=self.mod.WebSocketTimeoutException("secret")
        with self.assertRaises(feed.StreamTransport) as caught:r.send("fixture")
        self.assertEqual(caught.exception.label,"SOCKET_TIMEOUT")
    def test_unknown_error_not_retryable(self):
        r=self.reader();self.ws.recv.side_effect=ValueError("fixture")
        with self.assertRaises(ValueError):r.recv()
        for stage in ("STRATEGY","VALIDATION","PROFILE","REST","CLOSE"):
            self.assertIsNone(m.transport_reason(stage,TimeoutError()))
        self.assertEqual(m.transport_reason("STALE_GAP",TimeoutError()),"FRESHNESS_WINDOW")
        self.assertEqual(m.transport_reason("REGRESSION",TimeoutError()),"REGRESSION_LIMIT")
    def test_wait_stop_checked(self):
        clock=Mock(side_effect=[None,m.EmergencyStop()])
        pause=Mock()
        with self.assertRaises(m.EmergencyStop):m.reconnect_wait(clock,pause)
        pause.assert_called_once_with(1)
    def test_wait_cap(self):
        clock=Mock();pause=Mock();m.reconnect_wait(clock,pause)
        self.assertEqual(clock.call_count,3)
        self.assertEqual([a.args for a in pause.call_args_list],[(1,),(1,)])

class FeedRun(TestCase):
    def test_lifetime_budget_terminal_label(self):
        fixture=fixtures.Monitor();fixture.setUp()
        fixture.windows=[[feed.StreamTransport("SOCKET_TIMEOUT")],
                         [feed.StreamTransport("SOCKET_CLOSED")],
                         [feed.StreamTransport("SOCKET_RESET")]]
        fixture.quotes=[baseline(n) for n in (0,2,4)]
        r=fixture.simulate()
        self.assertEqual((r["stage"],r["reason"],r["retries"]),("RECEIVE","SOCKET_RESET",2))
        self.assertEqual(len(fixture.sockets),3)
    def test_strategy_timeout_never_reconnects(self):
        profile=dict(dhanClientId="123",tokenValidity="22/12/2026 09:00",
                     dataPlan="Active",dataValidity="2027-01-01")
        ws=Mock();clock=[0]
        packets=iter(stream(0))
        def recv():
            item=next(packets);clock[0]=int.from_bytes(item[22:26],"little")-100
            return item
        ws.recv.side_effect=recv
        with patch.object(m.feed,"_read",side_effect=[profile,MASTER,baseline(0)]),patch.object(m.feed,"_socket",return_value=ws) as connect:
            report=m.run("123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),consent=True,watch=True,
                         clock=lambda:at(clock[0]),guard=Mock(),observer=Mock(side_effect=TimeoutError()))
        self.assertEqual((report["stage"],report["retries"]),("STRATEGY",0))
        connect.assert_called_once()
    def test_reconnect_budget_survives_fresh_quotes_and_replays(self):
        profile=dict(dhanClientId="123",tokenValidity="22/12/2026 09:00",
                     dataPlan="Active",dataValidity="2027-01-01")
        sockets=[];clock=[0]
        for offset in (0,6,12):
            ws=Mock()
            packets=iter(stream(offset)+[feed.StreamTransport("SOCKET_TIMEOUT")])
            def recv(items=packets):
                item=next(items)
                if isinstance(item,Exception):raise item
                clock[0]=int.from_bytes(item[22:26],"little")-100
                return item
            ws.recv.side_effect=recv;sockets.append(ws)
        def pause(n):clock[0]+=n
        with TemporaryDirectory() as tmp,patch.object(m.feed,"_read",side_effect=[
                profile,MASTER,baseline(0),profile,baseline(6),profile,baseline(12)]) as read,patch.object(
                m.feed,"_socket",side_effect=sockets) as connect:
            root=Path(tmp)
            x.e.w.worker(root,"123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),
                         clock=lambda:at(clock[0]),pause=pause)
            final=x.e.w.read(root,audit=True)
            self.assertEqual((final["samples"],final["stage"],final["reason"],final["retries"]),
                             (6,"RECEIVE","SOCKET_TIMEOUT",2))
            self.assertEqual(connect.call_count,3)
            self.assertEqual(sum(a.args[0]=="profile" for a in read.call_args_list),3)
            self.assertEqual(final["broker_orders_transmitted"],0)
            for ws in sockets:ws.close.assert_called_once()

    def test_gap_publish_timeout_never_reconnects(self):
        from test_dhan_monitor import packet
        profile=dict(dhanClientId="123",tokenValidity="22/12/2026 09:00",
                     dataPlan="Active",dataValidity="2027-01-01")
        ws=Mock();clock=[0]
        def recv():
            clock[0]=6
            return packet(101,6)
        ws.recv.side_effect=recv
        with patch.object(m.feed,"_read",side_effect=[profile,MASTER,baseline(0)]),patch.object(
                m.feed,"_socket",return_value=ws) as connect:
            r=m.run("123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),consent=True,watch=True,
                    clock=lambda:at(clock[0]),guard=Mock(),observer=Mock(),
                    publish=Mock(side_effect=TimeoutError("private")))
        self.assertEqual((r["stage"],r["reason"],r["retries"]),("STRATEGY","JOURNAL_WRITE",0))
        connect.assert_called_once()
        self.assertNotIn("private",json.dumps(r))

    def test_handshake_reason_fixed_no_retry(self):
        profile=dict(dhanClientId="123",tokenValidity="22/12/2026 09:00",
                     dataPlan="Active",dataValidity="2027-01-01")
        with patch.object(m.feed,"_read",side_effect=[profile,MASTER,baseline(0)]),patch.object(m.feed,"_socket",side_effect=feed.StreamDenied("HANDSHAKE_401")) as connect:
            r=m.run("123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),consent=True,clock=lambda:at(0))
        self.assertEqual((r["stage"],r["reason"],r["retries"]),("CONNECT","HANDSHAKE_401",0))
        connect.assert_called_once()

class Reports(TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=Path(temp.name);(self.root/"owner.lock").touch()
        self.folder=self.root/e.BASE.date().isoformat();self.folder.mkdir()
        (self.root/"latest").write_text(self.folder.name)
    def journal(self,reason=None):
        j=x.e.w.Journal(self.folder)
        for i in range(1,9):j.observe(e.fixture(i))
        j.publish(dict(stage="RECEIVE"));j.publish(dict(stage="RECONNECT"))
        j.finish(dict(status="BLOCKED",stage="RECEIVE",retries=2,reason=reason))
    def test_legacy_reason_unknown(self):
        self.journal();before=(self.folder/"events.sqlite").read_bytes()
        r=x.receive_audit(self.root)
        self.assertTrue(r["terminal_reason_legacy_unknown"])
        self.assertFalse(r["actual_feed_repaired"])
        self.assertEqual((r["samples"],r["closed"],r["retry_count"]),(8,1,2))
        self.assertEqual((self.folder/"events.sqlite").read_bytes(),before)
    def test_new_terminal_reason_is_readable(self):
        self.journal("SOCKET_TIMEOUT")
        r=x.receive_audit(self.root,self.folder.name)
        self.assertEqual(r["reason"],"SOCKET_TIMEOUT")
        self.assertFalse(r["underlying_root_cause_proven"])
    def test_reason_allowlist(self):
        self.journal("token-private")
        r=x.receive_audit(self.root)
        self.assertIsNone(r["reason"])
        self.assertNotIn("token-private",json.dumps(r))
    def test_costs_real_replay(self):
        self.journal()
        r=x.cost_audit(self.root)
        partial=r["partial"]
        self.assertEqual((partial["closed"],r["eligible"]["closed"]),(1,0))
        self.assertEqual(partial["net_paise"],partial["movement_paise"]-partial["cost_hurdle_paise"])
        self.assertTrue(r["descriptive_only"])
    def test_validation_excludes_partial(self):
        self.journal()
        r=x.validation_plan(self.root)
        self.assertEqual((r["eligible_days"],r["partial_days"],r["more_full_days"]),(0,1,3))
        self.assertFalse(r["weights_changed"])
    def test_active_lock_blocks_audit(self):
        self.journal()
        with (self.root/"owner.lock").open("rb") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            for fn in (x.receive_audit,x.cost_audit,x.validation_plan):
                with self.assertRaises(BlockingIOError):fn(self.root)
