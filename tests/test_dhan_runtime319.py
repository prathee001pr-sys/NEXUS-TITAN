from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
from contextlib import closing
import fcntl
import sqlite3

from nexus_titan.operations import dhan_runtime319 as r
from test_dhan_session_watch import sample


class Runtime(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/'owner.lock').touch()
        self.t=datetime(2026,12,28,11,20,tzinfo=r.auth.feed.IST)
        self.folder=self.root/self.t.date().isoformat()
        self.store=Mock()
        self.store.read.return_value=dict(state='ACTIVE',client='123',token='fixture')
        self.until=self.t.replace(hour=22)

    def clock(self):return self.t

    def journal(self,stage='CONNECT',quotes=False):
        self.folder.mkdir()
        (self.root/'latest').write_text(self.folder.name)
        j=r.w.Journal(self.folder)
        if quotes:j.observe(sample(1))
        j.finish(dict(status='BLOCKED',stage=stage,retries=0))

    def test_empty_connect_not_normal_audit(self):
        self.journal()
        self.assertEqual(r.empty_connect(self.folder)['samples'],0)
        with self.assertRaises(ValueError):r.w.read(self.folder,audit=True)

    def test_retry_preflight(self):
        self.journal()
        with patch.object(r,'dependency',return_value='1.7.0'),patch.object(r.auth,'profile',return_value=(self.t,self.until,self.until)):
            result=r.preflight(self.root,self.store,'retry',self.clock)
        self.assertEqual(result['prior'],'SAME_DAY_EMPTY_CONNECT_REPLAY_PASS')
        self.assertFalse(result['full_day_credit_candidate'])
        self.assertFalse(result['starts_worker'])
        self.assertEqual(len(list(self.root.glob('*-blocked-*'))),0)

    def test_retry_once(self):
        self.journal()
        (self.root/(self.folder.name+'-blocked-previous')).mkdir()
        with self.assertRaises(ValueError):r.prior(self.root,self.t.date(),True)

    def test_stop_blocks_retry(self):
        self.journal()
        (self.folder/'STOP').touch()
        with self.assertRaises(ValueError):r.prior(self.root,self.t.date(),True)

    def test_wrong_stage_blocks_retry(self):
        self.journal('PROFILE')
        with self.assertRaises(ValueError):r.prior(self.root,self.t.date(),True)

    def test_quotes_block_retry(self):
        self.journal(quotes=True)
        with self.assertRaises(ValueError):r.prior(self.root,self.t.date(),True)

    def test_tamper_blocks_retry(self):
        self.journal()
        with closing(sqlite3.connect(self.folder/'events.sqlite')) as db,db:
            db.execute("DELETE FROM events WHERE seq=1")
        with self.assertRaises(ValueError):r.prior(self.root,self.t.date(),True)

    def test_next_day_empty_connect_allowed(self):
        self.journal()
        self.assertEqual(r.prior(self.root,(self.t+timedelta(days=1)).date(),False),'PRIOR_EMPTY_CONNECT_REPLAY_PASS')

    def test_dependency_failure_before_profile(self):
        self.journal()
        with patch.object(r,'dependency',side_effect=ModuleNotFoundError),patch.object(r.auth,'profile') as profile:
            with self.assertRaises(ModuleNotFoundError):r.preflight(self.root,self.store,'retry',self.clock)
            profile.assert_not_called()

    def test_probe_closes_without_subscription(self):
        ws=Mock()
        with patch.object(r,'dependency',return_value='1.7.0'),patch.object(r.feed,'_socket',return_value=ws):
            result=r.probe(self.root,self.store)
        ws.close.assert_called_once()
        ws.send.assert_not_called()
        self.assertEqual(result['handshake'],'PASS')

    def test_lock_denies_probe(self):
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with patch.object(r,'dependency') as dep:
                with self.assertRaises(BlockingIOError):r.probe(self.root,self.store)
                dep.assert_not_called()

    def test_expired_coverage_no_archive(self):
        self.journal()
        with patch.object(r,'dependency',return_value='1.7.0'),patch.object(r.w,'now',return_value=self.t),patch('sys.stdin.isatty',return_value=True),patch('sys.stdout.isatty',return_value=True),patch('builtins.input',side_effect=['RETRY','SIM','24000','63000']),patch.object(r.auth,'profile',return_value=(self.t,self.t,self.t)),patch.object(r.w.os,'fork') as fork:
            with self.assertRaises(ValueError):r.launch(self.root,self.store,'retry')
            fork.assert_not_called()
        self.assertTrue(self.folder.exists())
        self.assertEqual(len(list(self.root.glob('*-blocked-*'))),0)

    def test_archive_before_worker_start(self):
        self.journal()
        with patch.object(r,'dependency',return_value='1.7.0'),patch.object(r.w,'now',return_value=self.t),patch('sys.stdin.isatty',return_value=True),patch('sys.stdout.isatty',return_value=True),patch('builtins.input',side_effect=['RETRY','SIM','24000','63000']),patch.object(r.auth,'profile',return_value=(self.t,self.until,self.until)),patch.object(r.w.os,'fork',return_value=123) as fork,patch.object(r.w,'sleep'),patch.object(r.w,'active',return_value=False),patch.object(r.w,'status'):
            r.launch(self.root,self.store,'retry')
            fork.assert_called_once()
        archives=list(self.root.glob('*-blocked-*'))
        self.assertEqual(len(archives),1)
        self.assertEqual(r.empty_connect(archives[0])['samples'],0)
        self.assertTrue(self.folder.exists())
        with self.assertRaises(ValueError):r.prior(self.root,self.t.date(),True)
