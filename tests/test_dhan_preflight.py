from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, Mock
import fcntl
from nexus_titan.operations import dhan_preflight as p

class Preflight(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name); (self.root/'owner.lock').touch()
        self.t=datetime(2026,12,28,9,5,tzinfo=p.auth.feed.IST)
        self.store=Mock()
        self.health=dict(state='PROFILE_ACTIVE',checked_at=self.t.isoformat(),usable_until=self.t.replace(hour=22).isoformat())
    def clock(self):return self.t
    def run_check(self):return p.preflight(self.root,self.store,self.clock,Mock())
    def test_first_day(self):
        with patch.object(p.auth,'health',return_value=self.health):
            out=self.run_check()
        self.assertTrue(out['eligible']); self.assertFalse(out['starts_worker']); self.assertFalse(out['exchange_calendar_verified'])
        self.assertEqual(list(self.root.iterdir()),[self.root/'owner.lock'])
    def test_retry_timeout(self):
        with patch.object(p.auth,'health',side_effect=[p.auth.Diagnostic('PROFILE_HEALTH','TIMEOUT'),self.health]) as h:
            pause=Mock(); out,n=p.health_retry(self.store,self.clock,pause)
        self.assertEqual(n,2); self.assertEqual(h.call_count,2); pause.assert_called_once_with(2)
    def test_no_retry_auth_or_tls(self):
        for reason in ('HTTP_STATUS','TLS','VALIDATION'):
            with patch.object(p.auth,'health',side_effect=p.auth.Diagnostic('PROFILE_HEALTH',reason)) as h:
                with self.assertRaises(p.auth.Diagnostic):p.health_retry(self.store,self.clock,Mock())
                self.assertEqual(h.call_count,1)
    def test_retry_exhausted(self):
        with patch.object(p.auth,'health',side_effect=p.auth.Diagnostic('PROFILE_HEALTH','TRANSPORT')) as h:
            with self.assertRaises(p.auth.Diagnostic):p.health_retry(self.store,self.clock,Mock())
            self.assertEqual(h.call_count,2)
    def test_no_weekend(self):
        self.t-=timedelta(days=1)
        with patch.object(p.auth,'health') as h:
            self.assertEqual(self.run_check()['reason'],'OUTSIDE_START_WINDOW'); h.assert_not_called()
    def test_no_late(self):
        self.t=self.t.replace(hour=15,minute=20)
        with patch.object(p.auth,'health') as h:
            self.assertFalse(self.run_check()['eligible']); h.assert_not_called()
    def test_no_active_worker(self):
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with patch.object(p.auth,'health') as h:
                with self.assertRaises(BlockingIOError):self.run_check()
                h.assert_not_called()
    def test_short_coverage(self):
        self.health['usable_until']=self.t.replace(hour=15,minute=29).isoformat()
        with patch.object(p.auth,'health',return_value=self.health):self.assertEqual(self.run_check()['reason'],'COVERAGE_SHORT')
    def test_invalid_token(self):
        with patch.object(p.auth,'health',return_value={'state':'REAUTH_REQUIRED'}):self.assertEqual(self.run_check()['reason'],'REAUTH_REQUIRED')
    def test_window_change(self):
        self.t=self.t.replace(hour=15,minute=19)
        def health(*args):
            self.t+=timedelta(minutes=1); return self.health
        with patch.object(p.auth,'health',side_effect=health):self.assertEqual(self.run_check()['reason'],'WINDOW_CHANGED')
    def test_orphan(self):
        (self.root/self.t.date().isoformat()).mkdir()
        with patch.object(p.auth,'health') as h:
            self.assertEqual(self.run_check()['reason'],'ORPHAN_JOURNAL');h.assert_not_called()
    def test_prior_interrupted(self):
        prior=self.root/'2026-12-23';prior.mkdir();(self.root/'latest').write_text(prior.name)
        with patch.object(p.w,'read',return_value={'samples':5}),patch.object(p.auth,'health') as h:
            self.assertEqual(self.run_check()['reason'],'INTERRUPTED');h.assert_not_called()
    def test_prior_flat_replay(self):
        prior=self.root/'2026-12-23';prior.mkdir();(self.root/'latest').write_text(prior.name)
        r=dict(stage='SESSION_END',position=None,pending=None,halted=False,samples=5)
        with patch.object(p.w,'read',return_value=r) as read,patch.object(p.auth,'health',return_value=self.health):
            self.assertEqual(self.run_check()['prior'],'PRIOR_FLAT_REPLAY_PASS')
            read.assert_called_with(prior,audit=True)
    def test_audit_no_promotion(self):
        with patch.object(p.readiness,'sessions',return_value={'eligible_days':3,'required_days':3}):
            out=p.audit(self.root)
        self.assertTrue(out['distinct_day_requirement_met']);self.assertFalse(out['promotion']);self.assertFalse(out['live_trading_authorized'])
    def test_previous_orphan_day(self):
        (self.root/'2026-12-23').mkdir()
        with patch.object(p.auth,'health') as h:
            self.assertEqual(self.run_check()['reason'],'ORPHAN_JOURNAL');h.assert_not_called()
    def test_stale_latest(self):
        for day in ('2026-12-22','2026-12-23'):(self.root/day).mkdir()
        (self.root/'latest').write_text('2026-12-22')
        with patch.object(p.auth,'health') as h:
            self.assertEqual(self.run_check()['reason'],'ORPHAN_JOURNAL');h.assert_not_called()
