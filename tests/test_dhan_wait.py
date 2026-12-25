from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from test_dhan_monitor import at, baseline, stream, MASTER
from nexus_titan.operations import dhan_session_watch as w

m = w.m


class Recovery(TestCase):
    def setUp(self):
        self.t = 6
        self.read_times = []
        self.events = []
        self.pairs = [m.nearest(MASTER, at(0).date(), k, ref) for k,ref in zip(m.SYMBOLS,(24000,63000))]
        self.out = {}
        self.latest = {}

    def wait(self, quotes, retry=True, cancel=False):
        def read(*args):
            self.read_times.append(self.t)
            return next(quotes)
        def now():
            if cancel and self.t > 6:
                raise m.EmergencyStop()
            return at(self.t)
        def sleep(n):
            self.t += n
        quotes = iter(quotes)
        with patch.object(m.feed,"_read",side_effect=read):
            return m.baseline("123","private.fixture", self.pairs, self.latest, now,
                              sleep, self.events.append, self.out, retry=retry)

    def test_recovers(self):
        result = self.wait([baseline(0),baseline(1),baseline(9)])
        self.assertEqual(self.read_times,[6,8,10])
        self.assertEqual(set(result),{101,102,201,202})
        self.assertTrue(all(item.traded == at(9) for item in result.values()))
        self.assertNotIn("delay",self.out)

    def test_age(self):
        quote = baseline(6)
        quote["data"]["NSE_FNO"]["202"]["last_trade_time"] = "21/12/2026 10:00:00"
        self.wait([quote,baseline(8)])
        self.assertEqual(self.events[0]["delay"],dict(leg="BANKNIFTY_PE", ms=6000, attempt=1, reason="STALE_TRADE"))

    def test_skew(self):
        quote = baseline(6)
        quote["data"]["NSE_FNO"]["101"]["last_trade_time"] = "21/12/2026 10:00:03"
        self.wait([quote,baseline(8)])
        self.assertEqual(self.events[0]["delay"]["leg"], "NIFTY_PAIR")

    def test_age_limit_inclusive(self):
        self.assertEqual(len(self.wait([baseline(1)])),4)

    def test_stop(self):
        self.assertRaises(m.EmergencyStop,self.wait,[baseline(0)],cancel=True)
        self.assertEqual(self.read_times,[6])

    def test_does_not_retry_format(self):
        quote = baseline(6)
        quote["data"]["NSE_FNO"]["201"]["last_trade_time"] = "private.fixture"
        self.assertRaises(m.feed.QuoteDenied,self.wait,[quote])
        self.assertFalse(self.events)

    def test_failed_snapshot_never_committed(self):
        self.assertRaises(ValueError,self.wait,[baseline(0)]*6)
        self.assertEqual(self.read_times,[6,8,10,12,14,16])
        self.assertEqual(self.out["delay"]["attempt"],6)
        self.assertFalse(self.latest)

    def test_no_legacy_retries(self):
        self.assertRaises(ValueError,self.wait,[baseline(0)],False)
        self.assertEqual(len(self.read_times),1)

    def test_no_rewind(self):
        self.latest = self.wait([baseline(6)])
        result = self.wait([baseline(0),baseline(5),baseline(10)])
        self.assertTrue(all(item.traded==at(10) for item in result.values()))
        self.assertEqual(self.events[-1]["gap"],"BOTH_NIFTY_CE")
        self.assertTrue(all(item.traded==at(6) for item in self.latest.values()))

    def test_end_to_end(self):
        profile = dict(dhanClientId="123",tokenValidity="22/12/2026 09:00",
                       dataPlan="Active",dataValidity="2027-01-01")
        ws1,ws2 = Mock(),Mock()
        ws1.recv.side_effect = [TimeoutError()]
        items = iter(stream(10)+[KeyboardInterrupt()])
        def recv():
            item = next(items)
            if isinstance(item,BaseException):
                raise item
            self.t = int.from_bytes(item[22:26],"little")-100
            return item
        def pause(n):
            self.t += n
        ws2.recv.side_effect = recv
        with TemporaryDirectory() as tmp, patch.object(m.feed,"_read",side_effect=[
                profile,MASTER,baseline(6),profile,baseline(0),baseline(10)]),patch.object(
                m.feed,"_socket",side_effect=[ws1,ws2]):
            w.worker(Path(tmp),"123","private.fixture",dict(NIFTY=24000,BANKNIFTY=63000),
                     clock=lambda:at(self.t),pause=pause)
            result = w.read(Path(tmp),True)
            self.assertEqual(result["samples"],2)
            self.assertEqual(result["broker_orders_transmitted"],0)
            self.assertNotIn(b"private.fixture",(Path(tmp)/"events.sqlite").read_bytes())
            ws1.close.assert_called_once()
            ws2.close.assert_called_once()

    def test_invalid_delay(self):
        self.assertRaises(ValueError,w.delay_fields,dict(reason="private.fixture",leg="NIFTY_CE",attempt=1,ms=6000))

    def test_subsequent_schema_error_clears_delay(self):
        quote = baseline(8)
        del quote["data"]["NSE_FNO"]["102"]
        self.assertRaises(ValueError,self.wait,[baseline(0),quote])
        self.assertNotIn("delay",self.out)

    def test_sixth_attempt_allowed(self):
        self.assertEqual(len(self.wait([baseline(0)]*5+[baseline(16)])),4)
        self.assertEqual(len(self.events),5)
        self.assertEqual(self.read_times[-1],16)

    def test_stop_in_second_sleep(self):
        def clock():
            if self.t >= 8:
                raise m.EmergencyStop()
            return at(self.t)
        def pause(n):
            self.t += n
        with patch.object(m.feed,"_read",return_value=baseline(0)) as request:
            self.assertRaises(m.EmergencyStop, m.baseline,"123","private.fixture",self.pairs,{},
                              clock,pause,self.events.append,self.out,retry=True)
        request.assert_called_once()

    def test_persistent_delay_in_journal(self):
        profile = dict(dhanClientId="123",tokenValidity="22/12/2026 09:00",
                       dataPlan="Active",dataValidity="2027-01-01")
        def pause(n):
            self.t += n
        with TemporaryDirectory() as tmp, patch.object(m.feed,"_read",side_effect=[
                profile,MASTER]+[baseline(0)]*6),patch.object(m.feed,"_socket") as socket:
            w.worker(Path(tmp),"123","private.fixture",dict(NIFTY=24000,BANKNIFTY=63000),
                     clock=lambda:at(self.t),pause=pause)
            result = w.read(Path(tmp))
            self.assertEqual(result["action"],"BLOCKED")
            self.assertEqual(result["reason"],"STALE_TRADE")
            self.assertEqual(result["delay"]["attempt"],6)
            self.assertEqual(result["delay"]["ms"],16000)
            self.assertEqual(result["samples"],0)
            socket.assert_not_called()
