from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
import fcntl
from nexus_titan.operations import dhan_evidence as e
from test_dhan_session_watch import sample,at,w

class Evidence(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve();(self.root/'owner.lock').touch()
        self.t=datetime(2026,12,28,22,10,tzinfo=e.auth.feed.IST)
        self.store=Mock();self.store.read.return_value=dict(state='ACTIVE',client='123',token='fixture')
    def clock(self):return self.t
    def journal(self,n=4,finish=False):
        folder=self.root/at(0).date().isoformat();folder.mkdir();(self.root/'latest').write_text(folder.name)
        j=w.Journal(folder)
        for i in range(1,n+1):j.observe(sample(i))
        if finish:j.finish(dict(status='STOPPED',stage='SESSION_END',retries=0))
        else:j.db.close()
        return folder
    def test_expiry_from_vault(self):
        old=dict(dhanClientId='123',tokenValidity='28/12/2026 22:14',dataPlan='Active',dataValidity='2027-01-01')
        fresh=dict(old,tokenValidity='29/12/2026 22:14')
        def action(*args):self.t+=timedelta(minutes=4,seconds=1)
        with patch.object(e.auth.feed,'_read',side_effect=[old,e.auth.feed.ProfileDenied(401),fresh]):
            r=e.lifecycle_evidence(self.store,'EXPIRY',action,lambda:'new.fixture',clock=self.clock,authorized=True)
        self.assertEqual(r['old_rejected_http'],401);self.assertFalse(r['vault_changed']);self.store.write.assert_not_called()
        self.assertNotIn('fixture',str(r));self.assertNotIn('123',str(r))
    def test_no_lifecycle_during_market(self):
        self.t=self.t.replace(hour=10)
        with patch.object(e.lifecycle,'prove') as p:
            with self.assertRaises(ValueError):e.lifecycle_evidence(self.store,'EXPIRY',Mock(),Mock(),clock=self.clock,authorized=True)
            p.assert_not_called();self.store.read.assert_not_called()
    def test_no_consent(self):
        with self.assertRaises(ValueError):e.lifecycle_evidence(self.store,'REVOKE',Mock(),Mock(),clock=self.clock)
        self.store.read.assert_not_called()
    def test_market_crossing_denied(self):
        self.t=self.t.replace(hour=8,minute=44)
        old=dict(dhanClientId='123',tokenValidity='28/12/2026 22:14',dataPlan='Active',dataValidity='2027-01-01')
        def action(*args):self.t+=timedelta(minutes=1)
        with patch.object(e.auth.feed,'_read',return_value=old) as read:
            with self.assertRaises(ValueError):e.lifecycle_evidence(self.store,'REVOKE',action,Mock(),clock=self.clock,authorized=True)
            self.assertEqual(read.call_count,1)
    def test_dh400_not_denial(self):
        old=dict(dhanClientId='123',tokenValidity='28/12/2026 22:14',dataPlan='Active',dataValidity='2027-01-01')
        def action(*args):self.t+=timedelta(minutes=4,seconds=1)
        with patch.object(e.auth.feed,'_read',side_effect=[old,e.auth.feed.ProfileDenied(400)]):
            fresh=Mock()
            with self.assertRaises(ValueError):e.lifecycle_evidence(self.store,'EXPIRY',action,fresh,clock=self.clock,authorized=True)
            fresh.assert_not_called()
    def test_match_active_historical(self):
        folder=self.journal(8,True);r=e.match_sample(self.root,folder.name,4)
        self.assertEqual((r['leg'],r['units']),('NIFTY_CE',10));self.assertTrue(r['active_position'])
        self.assertFalse(r['android_delivery_verified']);self.assertFalse(r['historical_pwa_state_verified']);self.assertEqual(r['replay'],'COMPLETE')
        self.assertIsNotNone(r['net_at_quote_paise'])
    def test_match_prefix(self):
        folder=self.journal();r=e.match_sample(self.root,folder.name,4)
        self.assertEqual(r['replay'],'INTERRUPTED_PREFIX');self.assertFalse(r['android_delivery_verified'])
    def test_match_invalid(self):
        folder=self.journal()
        for day,count in (('../bad',1),(folder.name,5),(folder.name,0)):
            with self.assertRaises(Exception):e.match_sample(self.root,day,count)
    def test_live_worker_blocks_historical(self):
        folder=self.journal()
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):e.match_sample(self.root,folder.name,4)
            with self.assertRaises(BlockingIOError):e.incident(self.root)
    def test_incident_open_stop_preserved(self):
        folder=self.journal();(folder/'STOP').touch();before=(folder/'events.sqlite').read_bytes()
        r=e.incident(self.root)
        self.assertEqual(r['classification'],'INTERRUPTED_OPEN');self.assertIsNone(r['net_paise'])
        self.assertTrue(r['stop_latched']);self.assertFalse(r['restart_allowed'])
        self.assertEqual((folder/'events.sqlite').read_bytes(),before);self.assertTrue((folder/'STOP').exists())
    def test_incident_flat(self):
        self.journal(1);r=e.incident(self.root)
        self.assertEqual(r['classification'],'INTERRUPTED_FLAT');self.assertFalse(r['restart_allowed'])
    def test_terminal(self):
        self.journal(8,True);self.assertEqual(e.incident(self.root)['classification'],'TERMINAL_REPLAYED')
    def test_preflight_after_full_day_window(self):
        self.t=self.t.replace(hour=9,minute=15)
        with patch.object(e.a,'launch_credentials') as p:
            r=e.strict_preflight(self.root,self.store,self.clock)
            self.assertEqual(r['reason'],'OUTSIDE_FULL_DAY_WINDOW');p.assert_not_called()
    def test_preflight_pass(self):
        self.t=self.t.replace(hour=9,minute=5);until=self.t.replace(hour=22)
        with patch.object(e.auth,'profile',return_value=(self.t,until,until)):
            r=e.strict_preflight(self.root,self.store,self.clock)
        self.assertTrue(r['eligible']);self.assertFalse(r['starts_worker']);self.assertNotIn('fixture',str(r))
    def test_preflight_exact_expiry_denied(self):
        self.t=self.t.replace(hour=9,minute=5);until=self.t.replace(hour=15,minute=30)
        with patch.object(e.auth,'profile',return_value=(self.t,until,until)):
            with self.assertRaises(Exception):e.strict_preflight(self.root,self.store,self.clock)
    def test_match_corrupt_report_denied(self):
        import sqlite3,json
        from contextlib import closing
        folder=self.journal(8,True)
        with closing(sqlite3.connect(folder/'events.sqlite')) as conn, conn:
            seq,raw=conn.execute("SELECT seq,report FROM events WHERE kind='QUOTE' ORDER BY seq LIMIT 1").fetchone()
            r=json.loads(raw);r['cash']+=1
            conn.execute('UPDATE events SET report=? WHERE seq=?',(w.encode(r),seq))
        with self.assertRaises(Exception):e.match_sample(self.root,folder.name,4)
    def test_preflight_duplicate_before_network(self):
        self.t=self.t.replace(hour=9,minute=5);(self.root/self.t.date().isoformat()).mkdir()
        with patch.object(e.auth,'profile') as p:
            self.assertFalse(e.strict_preflight(self.root,self.store,self.clock)['eligible']);p.assert_not_called()
