from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
import fcntl
from nexus_titan.operations import dhan_acceptance as a
from test_dhan_session_watch import sample,at,w

class Acceptance(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve();(self.root/'owner.lock').touch()
        self.t=datetime(2026,12,28,9,5,tzinfo=a.auth.feed.IST)
        self.store=Mock();self.store.read.return_value=dict(state='ACTIVE',client='123',token='fixture')
        self.until=self.t.replace(hour=22)
    def clock(self):return self.t
    def creds(self):return a.launch_credentials(self.root,self.store,self.t,self.clock,Mock())
    def test_guard_pass(self):
        with patch.object(a.auth,'profile',return_value=(self.t,self.until,self.until)):
            self.assertEqual(self.creds(),('123','fixture'))
        self.assertEqual(list(self.root.iterdir()),[self.root/'owner.lock'])
    def test_exact_expiry_denied(self):
        end=self.t.replace(hour=15,minute=30)
        with patch.object(a.auth,'profile',return_value=(self.t,end,end)):
            with self.assertRaises(ValueError):self.creds()
    def test_late_prompt_denied(self):
        initial=self.t;self.t=self.t.replace(minute=15)
        with patch.object(a.auth,'profile') as p:
            with self.assertRaises(ValueError):a.launch_credentials(self.root,self.store,initial,self.clock)
            p.assert_not_called()
    def test_cross_window_on_network(self):
        self.t=self.t.replace(minute=14,second=59)
        start=self.t
        def verify(*args):
            self.t+=timedelta(seconds=1);return self.t,self.until,self.until
        with patch.object(a.auth,'profile',side_effect=verify):
            with self.assertRaises(ValueError):a.launch_credentials(self.root,self.store,start,self.clock)
    def test_no_duplicate(self):
        (self.root/self.t.date().isoformat()).mkdir()
        with patch.object(a.auth,'profile') as p:
            with self.assertRaises(ValueError):self.creds()
            p.assert_not_called()
    def test_one_retry(self):
        with patch.object(a.auth,'profile',side_effect=[TimeoutError(),(self.t,self.until,self.until)]) as p:
            self.assertEqual(self.creds(),('123','fixture'));self.assertEqual(p.call_count,2)
    def test_no_retry_on_auth(self):
        with patch.object(a.auth,'profile',side_effect=a.auth.feed.ProfileDenied(401)) as p:
            with self.assertRaises(a.auth.Diagnostic):self.creds()
            self.assertEqual(p.call_count,1)
    def test_actual_launch_no_fork_after_late(self):
        with patch.object(w,'now',return_value=self.t),patch('sys.stdin.isatty',return_value=True),patch('sys.stdout.isatty',return_value=True),patch('builtins.input',side_effect=['SIM','24000','63000']),patch.object(a.auth,'profile',return_value=(self.t,self.t,self.t)),patch.object(w.os,'fork') as fork:
            with self.assertRaises(ValueError):a.launch(self.root,self.store)
            fork.assert_not_called();self.assertFalse((self.root/'latest').exists())
    def journal(self):
        folder=self.root/at(0).date().isoformat();folder.mkdir();(self.root/'latest').write_text(folder.name)
        return w.Journal(folder),folder
    def test_monitor_active_and_stale(self):
        j,folder=self.journal()
        self.addCleanup(j.db.close)
        for i in range(1,5):j.observe(sample(i))
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            out=a.monitor_receipt(self.root,lambda:at(9))
            self.assertTrue(out['active_position']);self.assertFalse(out['android_delivery_verified'])
            self.assertEqual(out['receipt']['units'],10);self.assertIsNotNone(out['receipt']['net_paise'])
            stale=a.monitor_receipt(self.root,lambda:at(15))
            self.assertIsNone(stale['receipt']['net_paise']);self.assertEqual(stale['receipt']['state'],'STALE')
    def test_full_minute_coverage(self):
        j,folder=self.journal()
        for i in range(375):j.observe(sample(i+1,rising=(),second=60*i-2700))
        j.finish(dict(status='STOPPED',stage='SESSION_END',retries=0))
        x=a.sessions(self.root);row=x['sessions'][0]
        self.assertTrue(row['eligible_full_session']);self.assertTrue(row['daily_reset']);self.assertEqual(row['missing_minutes'],0)
        self.assertEqual(row['intervals_over_5s'],374);self.assertFalse(x['continuous_feed_proven']);self.assertFalse(x['promotion'])
        self.assertEqual(row['event_sha256'],a.sessions(self.root)['sessions'][0]['event_sha256'])
    def test_partial(self):
        j,folder=self.journal()
        for i in range(1,9):j.observe(sample(i))
        j.finish(dict(status='STOPPED',stage='SESSION_END',retries=0))
        row=a.sessions(self.root)['sessions'][0]
        self.assertFalse(row['eligible_full_session']);self.assertGreater(row['missing_minutes'],0)
    def test_interrupted(self):
        j,folder=self.journal();j.observe(sample(1));j.db.close()
        self.assertEqual(a.sessions(self.root)['sessions'][0]['replay'],'UNVERIFIED')
    def test_active_lock_denies_audit(self):
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):a.sessions(self.root)
