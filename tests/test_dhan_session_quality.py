from contextlib import closing
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import fcntl
import sqlite3

from nexus_titan.operations import dhan_session_quality as q
from test_dhan_session_watch import sample, at, w


class Quality(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/'owner.lock').touch()
        self.folder=self.root/at(0).date().isoformat()
        self.folder.mkdir()
        (self.root/'latest').write_text(self.folder.name)

    def journal(self):
        j=w.Journal(self.folder)
        self.addCleanup(j.db.close)
        return j

    def finish(self,j):
        j.finish(dict(status='STOPPED',stage='SESSION_END',retries=0))

    def test_percentiles(self):
        self.assertIsNone(q.percentile([],95))
        self.assertEqual(q.percentile([4,1,3,2],50),2)
        self.assertEqual(q.percentile([4,1,3,2],95),4)

    def test_cost_adjusted(self):
        j=self.journal()
        for i in range(1,9):j.observe(sample(i))
        self.finish(j)
        row=q.report(self.root)['sessions'][0]
        self.assertEqual(row['feed']['interval_p95_ms'],2000)
        self.assertEqual(row['economics']['closed'],1)
        e=row['economics']
        self.assertEqual(e['movement']-e['break_even_movement_paise'],e['net'])
        self.assertEqual(e['by_leg']['NIFTY_CE']['net_paise'],e['net'])
        self.assertFalse(e['predictive_edge_proven'])
        self.assertFalse(row['eligible_full_session'])

    def test_pause_group_resumes_open(self):
        j=self.journal()
        for i in range(1,5):j.observe(sample(i))
        j.publish(dict(stage='RECONNECT'))
        j.publish(dict(stage='CONNECT'))
        j.observe(sample(9))
        self.finish(j)
        r=q.report(self.root)['sessions'][0]
        self.assertEqual(r['recovery']['pause_groups'],1)
        self.assertEqual(r['recovery']['resumed_groups'],1)
        self.assertEqual(r['recovery']['resumed_with_position'],1)
        self.assertEqual(r['recovery']['gap_exits'],1)
        self.assertEqual(r['feed']['interval_max_ms'],10000)
        self.assertFalse(r['recovery']['process_recovery_proven'])

    def test_unresumed_terminal_pause(self):
        j=self.journal()
        j.observe(sample(1))
        j.publish(dict(stage='RECONNECT'))
        self.finish(j)
        r=q.report(self.root)['sessions'][0]
        self.assertEqual(r['recovery']['unresumed_groups'],1)
        self.assertIsNone(r['feed']['interval_p95_ms'])

    def test_pause_before_first(self):
        j=self.journal()
        j.publish(dict(stage='CONNECT'))
        j.observe(sample(1))
        self.finish(j)
        r=q.report(self.root)['sessions'][0]
        self.assertEqual(r['recovery']['groups_before_first_quote'],1)

    def test_interrupted_open(self):
        j=self.journal()
        for i in range(1,5):j.observe(sample(i))
        j.db.close()
        r=q.report(self.root)
        self.assertEqual(r['interrupted_days'],1)
        self.assertEqual(r['sessions'][0]['open_units'],10)
        self.assertIsNone(r['sessions'][0]['economics'])
        self.assertIsNone(r['sessions'][0]['net_paise'])

    def test_tamper(self):
        j=self.journal();j.observe(sample(1));self.finish(j)
        with closing(sqlite3.connect(self.folder/'events.sqlite')) as conn,conn:
            conn.execute("DELETE FROM events WHERE seq=2")
        self.assertEqual(q.report(self.root)['unverified_days'],1)

    def test_full_minutes_not_feed_continuity(self):
        j=self.journal()
        for i in range(375):j.observe(sample(i+1,rising=(),second=60*i-2700))
        self.finish(j)
        x=q.report(self.root)
        self.assertEqual(x['eligible_days'],1)
        self.assertFalse(x['continuous_feed_proven'])
        self.assertFalse(x['days_threshold_met'])

    def test_precheck_same_day(self):
        j=self.journal();j.observe(sample(1));self.finish(j)
        x=q.precheck(self.root,lambda:at(0).replace(hour=9,minute=5))
        self.assertFalse(x['prior_clear'])
        self.assertFalse(x['profile_verified'])
        self.assertFalse(x['starts_worker'])

    def test_precheck_prior_flat(self):
        j=self.journal();j.observe(sample(1));self.finish(j)
        t=(at(0)+timedelta(days=1)).replace(hour=9,minute=5)
        x=q.precheck(self.root,lambda:t)
        self.assertTrue(x['prior_clear'])
        self.assertTrue(x['owner_preflight_required'])

    def test_lock(self):
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):q.report(self.root)
            with self.assertRaises(BlockingIOError):q.precheck(self.root)

    def test_fractional_gap(self):
        j=self.journal()
        j.observe(sample(1,rising=()))
        snap=sample(2,rising=(),second=7.0005)
        j.observe(snap)
        self.finish(j)
        r=q.report(self.root)['sessions'][0]
        self.assertEqual(r['feed']['intervals_over_5s'],1)
        self.assertEqual(r['feed']['interval_max_ms'],5000)

    def test_start_only_prefix(self):
        j=self.journal();j.db.close()
        r=q.report(self.root)['sessions'][0]
        self.assertEqual(r['replay'],'INTERRUPTED_PREFIX')
        self.assertIsNone(r['feed']['interval_p95_ms'])
        self.assertIsNone(r['economics'])
