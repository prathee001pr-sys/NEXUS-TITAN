from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import socket
import ssl

from nexus_titan.operations import dhan_monitor as m, dhan_operator325 as op
from test_dhan_monitor import at, baseline, stream, MASTER
from test_dhan_session_watch import sample, w


PROFILE=dict(dhanClientId="123",tokenValidity="22/12/2026 09:00",
             dataPlan="Active",dataValidity="2027-01-01")


class ProfileTests(TestCase):
    def call(self, errors, retry=True):
        self.out={}
        self.pause=Mock()
        with patch.object(m.feed,'_read',side_effect=errors) as read:
            try:
                return m.recheck_profile("123","fixture",lambda:at(0),self.pause,self.out,retry=retry)
            finally:
                self.calls=read.call_count

    def test_transient(self):
        for error in (TimeoutError("private"),ConnectionResetError(),m.feed.ProfileDenied(503),
                      socket.gaierror(socket.EAI_AGAIN,"private")):
            self.assertGreater(self.call([error,PROFILE]),at(0))
            self.assertEqual(self.calls,2)
            self.assertEqual(self.pause.call_count,2)
            self.assertNotIn('reason',self.out)

    def test_denied(self):
        for error,label in [(m.feed.ProfileDenied(400),'PROFILE_HTTP_400'),
                            (m.feed.ProfileDenied(401),'PROFILE_HTTP_401'),
                            (m.feed.ProfileDenied(403),'PROFILE_HTTP_403'),
                            (m.feed.ProfileDenied(429),'PROFILE_HTTP_429'),
                            (ssl.SSLCertVerificationError('private'),'PROFILE_TLS'),
                            (ValueError('private'),'PROFILE_VALIDATION')]:
            with self.assertRaises(ValueError):
                self.call([error,PROFILE])
            self.assertEqual(self.calls,1)
            self.assertEqual(self.out['reason'],label)
            self.pause.assert_not_called()

    def test_exhausted(self):
        with self.assertRaises(ValueError):
            self.call([TimeoutError(),TimeoutError()])
        self.assertEqual(self.calls,2)
        self.assertEqual(self.out['reason'],'PROFILE_TIMEOUT')

    def test_no_retry(self):
        with self.assertRaises(ValueError):
            self.call([TimeoutError()],retry=False)
        self.assertEqual(self.calls,1)

    def test_invalid_profile(self):
        with self.assertRaises(ValueError):
            self.call([dict(PROFILE,dataPlan='Inactive')])
        self.assertEqual(self.calls,1)
        self.assertEqual(self.out['reason'],'PROFILE_VALIDATION')

    def test_stop_during_retry(self):
        with patch.object(m.feed,'_read',side_effect=TimeoutError()) as read:
            now=Mock(side_effect=[at(0),m.EmergencyStop()])
            with self.assertRaises(m.EmergencyStop):
                m.recheck_profile("123","fixture",now,lambda n:None,{},retry=True)
        self.assertEqual(read.call_count,1)

    def test_stop_after_read(self):
        with patch.object(m.feed,'_read',return_value=PROFILE):
            with self.assertRaises(m.EmergencyStop):
                m.recheck_profile("123","fixture",Mock(side_effect=[at(0),m.EmergencyStop()]),
                                  lambda n:None,{},retry=True)

    def test_worker_reconnect_transient(self):
        a,b=Mock(),Mock()
        a.recv.side_effect=[TimeoutError()]
        b.recv.side_effect=stream(2)+[KeyboardInterrupt()]
        with TemporaryDirectory() as directory, patch.object(m.feed,'_read',side_effect=[
                PROFILE,MASTER,baseline(0),TimeoutError('private'),PROFILE,baseline(2)]) as read, patch.object(
                m.feed,'_socket',side_effect=[a,b]):
            w.worker(Path(directory),"123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),
                     clock=lambda:at(2+(b.recv.call_count+3)//4),pause=lambda n:None)
            r=w.read(Path(directory),True)
            self.assertEqual((r['samples'],r['retries'],r['broker_orders_transmitted']),(2,1,0))
            self.assertEqual([c.args[0] for c in read.call_args_list],
                             ['profile','master','quote','profile','profile','quote'])
            self.assertIsNone(r['reason'])

    def test_initial_profile_diagnostic(self):
        with patch.object(m.feed,'_read',side_effect=m.feed.ProfileDenied(401)) as read:
            result=m.run("123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),
                         consent=True,clock=lambda:at(0))
        self.assertEqual((result['stage'],result['reason']),('PROFILE','PROFILE_HTTP_401'))
        read.assert_called_once()


class OperatorTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/'owner.lock').touch()
        self.folder=self.root/at(0).date().isoformat()
        self.folder.mkdir()
        (self.root/'latest').write_text(self.folder.name)

    def test_aggregate(self):
        j=w.Journal(self.folder)
        for i in range(1,9):j.observe(sample(i))
        j.finish(dict(status='STOPPED',stage='SESSION_END',retries=0))
        s=op.summary(self.root)
        self.assertEqual(s['partial']['closed'],1)
        self.assertEqual(s['eligible']['closed'],0)
        self.assertEqual(s['partial']['expectancy_paise_ratio'],[s['partial']['net'],1])
        self.assertFalse(s['predictive_edge_proven'])
        self.assertEqual(s['broker_orders'],0)

    def test_unverified_excluded(self):
        j=w.Journal(self.folder)
        j.observe(sample(1))
        j.db.close()
        s=op.summary(self.root)
        self.assertEqual(s['interrupted_days'],1)
        self.assertEqual(s['partial']['days'],0)

    def test_no_trades(self):
        s=op.aggregate([])
        self.assertIsNone(s['profit_factor_ratio'])
        self.assertIsNone(s['expectancy_paise_ratio'])

    def test_receipt(self):
        r=dict(receipt=dict(samples=4,net_paise=None,units=10,broker_orders=0),
               sample_epoch_ms=1,sample_age_ms=9,active_position=True)
        with patch.object(op.d,'health',return_value=r):
            out=op.receipt(self.root)
        self.assertIsNone(out['net_paise'])
        self.assertFalse(out['android_delivery_verified'])
        self.assertFalse(out['restart_allowed'])

    def test_historical_failure_is_not_invented(self):
        j=w.Journal(self.folder)
        j.observe(sample(1))
        j.finish(dict(status='BLOCKED',stage='REAUTH',retries=1))
        self.assertIsNone(op.summary(self.root)['latest']['profile_failure'])

    def test_safe_terminal_diagnostic(self):
        j=w.Journal(self.folder)
        j.observe(sample(1))
        j.finish(dict(status='BLOCKED',stage='REAUTH',retries=1,reason='PROFILE_TIMEOUT'))
        self.assertEqual(op.summary(self.root)['latest']['profile_failure'],'PROFILE_TIMEOUT')

    def test_unsafe_reason_not_disclosed(self):
        j=w.Journal(self.folder)
        j.observe(sample(1))
        j.finish(dict(status='BLOCKED',stage='REAUTH',retries=1,reason='private.fixture'))
        self.assertIsNone(op.summary(self.root)['latest']['profile_failure'])


class BoundaryTests(TestCase):
    def test_cutoff_after_upgrade_before_subscription(self):
        ws=Mock()
        t=at(0)
        def connect(*args):
            nonlocal t
            t=t.replace(hour=15,minute=30)
            return ws
        guard=Mock()
        with patch.object(m.feed,'_read',side_effect=[PROFILE,MASTER,baseline(0)]), patch.object(
                m.feed,'_socket',side_effect=connect):
            result=m.run("123","fixture",dict(NIFTY=24000,BANKNIFTY=63000),
                         consent=True,watch=True,clock=lambda:t,pause=lambda n:None,
                         guard=guard,observer=Mock())
        self.assertEqual((result['status'],result['stage']),('STOPPED','SESSION_END'))
        ws.send.assert_not_called()
        ws.close.assert_called_once()

    def test_no_receive_after_stop(self):
        ws=Mock()
        pairs=[m.nearest(MASTER,at(0).date(),k,ref) for k,ref in zip(m.SYMBOLS,(24000,63000))]
        mapping={k:p for p in pairs for k in p.ids}
        latest={k:m.feed.full(__import__('test_dhan_monitor').packet(k,0),p,at(0)) for k,p in mapping.items()}
        with self.assertRaises(m.EmergencyStop):
            m.fresh(ws,mapping,latest,Mock(side_effect=[at(0),m.EmergencyStop()]),{})
        ws.recv.assert_not_called()
