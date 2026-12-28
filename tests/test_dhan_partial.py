from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
from nexus_titan.operations import dhan_partial as p


class Partial(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/'owner.lock').touch()
        self.t=datetime(2026,12,28,9,16,tzinfo=p.auth.feed.IST)
        self.until=self.t.replace(hour=22)
        self.store=Mock()
        self.store.read.return_value=dict(state='ACTIVE',client='123',token='fixture')

    def clock(self):
        return self.t

    def test_window_boundaries(self):
        self.assertFalse(p.partial_window(self.t-timedelta(microseconds=1)))
        self.assertTrue(p.partial_window(self.t))
        self.assertFalse(p.partial_window(self.t.replace(hour=15,minute=0)))
        self.assertFalse(p.partial_window(self.t-timedelta(days=1)))

    def test_preflight_only(self):
        with patch.object(p.auth,'profile',return_value=(self.t,self.until,self.until)):
            r=p.preflight(self.root,self.store,self.clock)
        self.assertTrue(r['eligible'])
        self.assertFalse(r['full_day_credit'])
        self.assertFalse(r['starts_worker'])
        self.assertEqual(list(self.root.iterdir()),[self.root/'owner.lock'])

    def test_existing_day_denied(self):
        (self.root/self.t.date().isoformat()).mkdir()
        with patch.object(p.auth,'profile') as verify:
            r=p.preflight(self.root,self.store,self.clock)
            self.assertFalse(r['eligible'])
            verify.assert_not_called()

    def test_short_coverage(self):
        end=self.t.replace(hour=15,minute=30)
        with patch.object(p.auth,'profile',return_value=(self.t,end,end)):
            with self.assertRaises(ValueError):
                p.credentials(self.root,self.store,self.t,self.clock)

    def test_cross_window(self):
        self.t=self.t.replace(hour=14,minute=59,second=59)
        start=self.t
        def verify(*args):
            self.t+=timedelta(seconds=1)
            return self.t,self.until,self.until
        with patch.object(p.auth,'profile',side_effect=verify):
            with self.assertRaises(ValueError):
                p.credentials(self.root,self.store,start,self.clock)

    def test_no_fork_on_denied_profile(self):
        with patch.object(p.w,'now',return_value=self.t),patch('sys.stdin.isatty',return_value=True),patch('sys.stdout.isatty',return_value=True),patch('builtins.input',side_effect=['PARTIAL','SIM','24000','63000']),patch.object(p.auth,'profile',return_value=(self.t,self.t,self.t)),patch.object(p.w.os,'fork') as fork:
            with self.assertRaises(ValueError):
                p.launch(self.root,self.store)
            fork.assert_not_called()
            self.assertFalse((self.root/'latest').exists())

    def test_partial_journal_never_full_day(self):
        from test_dhan_session_watch import sample,at,w
        folder=self.root/at(0).date().isoformat()
        folder.mkdir()
        j=w.Journal(folder)
        for i in range(1,375):
            j.observe(sample(i,rising=(),second=60*i-2700))
        j.finish(dict(status='STOPPED',stage='SESSION_END',retries=0))
        r=p.a.session_record(folder)
        self.assertEqual(r['missing_minutes'],1)
        self.assertFalse(r['eligible_full_session'])

    def test_owner_declines(self):
        with patch.object(p.w,'now',return_value=self.t),patch('sys.stdin.isatty',return_value=True),patch('sys.stdout.isatty',return_value=True),patch('builtins.input',return_value='NO'),patch.object(p.w,'launch') as launch:
            with self.assertRaises(ValueError):
                p.launch(self.root,self.store)
            launch.assert_not_called()
