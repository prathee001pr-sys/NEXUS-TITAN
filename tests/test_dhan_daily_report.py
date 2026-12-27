from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
import fcntl
import sqlite3

from nexus_titan.operations import dhan_daily_report as d
from test_dhan_session_watch import sample, at, w


class Daily(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/'owner.lock').touch()
        self.folder=self.root/at(0).date().isoformat()
        self.folder.mkdir()
        (self.root/'latest').write_text(self.folder.name)

    def journal(self, n=8, finish=True, **kw):
        j=w.Journal(self.folder)
        self.addCleanup(j.db.close)
        for i in range(1,n+1):
            j.observe(sample(i,**kw))
        if finish:
            j.finish(dict(status='STOPPED',stage='SESSION_END',retries=0))
        return j

    def test_costs(self):
        self.journal()
        x=d.report(self.root)
        r=x['sessions'][0]
        self.assertEqual(r['replay'],'PASS')
        self.assertEqual(r['closed'],1)
        self.assertEqual(r['costs_paise']['gross'],1000)
        self.assertEqual(r['costs_paise']['net'],r['net_paise'])
        self.assertEqual(r['costs_paise']['fees'],r['fees_paise'])
        self.assertEqual(x['eligible']['days'],0)
        self.assertEqual(x['partial']['days'],1)
        self.assertFalse(x['promotion'])
        self.assertEqual(x['broker_orders'],0)

    def test_feed_metrics(self):
        self.journal(rising=())
        r=d.daily(self.folder)
        self.assertEqual(r['closed'],0)
        for x in r['feed'].values():
            self.assertEqual(x,dict(samples=8,trade_age_ms_max=0,spread_paise_max=10,spread_bps_ceil_max=10))
        self.assertTrue(r['accepted_quotes_only'])

    def test_full_day_not_continuity_proof(self):
        j=w.Journal(self.folder)
        for i in range(375):
            j.observe(sample(i+1,rising=(),second=60*i-2700))
        j.finish(dict(status='STOPPED',stage='SESSION_END',retries=0))
        x=d.report(self.root)
        self.assertEqual(x['eligible']['days'],1)
        self.assertEqual(x['partial']['days'],0)
        self.assertEqual(x['sessions'][0]['intervals_over_5s'],374)
        self.assertFalse(x['continuous_feed_proven'])
        self.assertFalse(x['days_threshold_met'])

    def test_tamper_excluded(self):
        self.journal()
        with closing(sqlite3.connect(self.folder/'events.sqlite')) as conn,conn:
            conn.execute('DELETE FROM events WHERE seq=3')
        x=d.report(self.root)
        self.assertEqual(x['unverified_days'],1)
        self.assertEqual(x['verified']['days'],0)

    def test_interrupted_excluded(self):
        self.journal(finish=False)
        self.assertEqual(d.report(self.root)['unverified_days'],1)

    def test_worker_lock(self):
        self.journal()
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                d.report(self.root)

    def test_health_stale_position(self):
        self.journal(n=4,finish=False)
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            fresh=d.health(self.root,lambda:at(9))
            stale=d.health(self.root,lambda:at(15))
        self.assertTrue(fresh['feed_fresh'])
        self.assertEqual(fresh['sample_age_ms'],1000)
        self.assertTrue(stale['operator_attention'])
        self.assertIsNone(stale['receipt']['net_paise'])
        self.assertFalse(stale['restart_allowed'])
        self.assertFalse(stale['android_delivery_verified'])

    def test_health_terminal(self):
        self.journal()
        x=d.health(self.root,lambda:at(20))
        self.assertFalse(x['feed_fresh'])
        self.assertEqual(x['receipt']['state'],'STOPPED')
        self.assertFalse(x['promotion'])

    def test_watch_bounded(self):
        self.journal(n=4,finish=False)
        emit=Mock()
        pause=Mock()
        times=iter(at(i) for i in (9,11,13,15,17,19))
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            d.watch(self.root,emit,lambda:next(times),pause)
        self.assertEqual(emit.call_count,6)
        self.assertEqual(pause.call_count,5)
        self.assertTrue(emit.call_args_list[0].args[0]['feed_fresh'])
        self.assertFalse(emit.call_args_list[-1].args[0]['feed_fresh'])
        self.assertTrue(any(c.args[0]['changed'] for c in emit.call_args_list))

    def test_report_empty(self):
        self.folder.rmdir()
        x=d.report(self.root)
        self.assertEqual(x['verified']['days'],0)
        self.assertFalse(x['days_threshold_met'])
