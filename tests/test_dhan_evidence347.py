from datetime import timedelta
import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch
from nexus_titan.operations import dhan_evidence347 as x

class Evidence347(TestCase):
    def setUp(self):
        t=TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root=Path(t.name);(self.root/'owner.lock').touch()
    def test_real_isolated_process_loss(self):
        r=x.recovery_drill()
        self.assertEqual([c['classification'] for c in r['cases']],['INTERRUPTED_OPEN','INTERRUPTED_FLAT'])
        self.assertIsNone(r['cases'][0]['display_net_paise'])
        self.assertFalse(r['actual_market_recovery_verified'])
        self.assertFalse(r['real_worker_touched'])
    def test_worker_lock_blocks_auth_before_prompt(self):
        store=Mock();confirm=Mock()
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            self.assertTrue(x.auth_plan(self.root)['worker_lock_busy'])
            with self.assertRaises(BlockingIOError):
                x.auth_proof(self.root,store,'REVOKE',confirm,Mock(),Mock())
        store.read.assert_not_called();confirm.assert_not_called()
    def test_market_auth_denied(self):
        store=Mock();confirm=Mock()
        with self.assertRaises(ValueError):
            x.auth_proof(self.root,store,'EXPIRY',confirm,Mock(),Mock(),lambda:x.BASE)
        store.read.assert_not_called();confirm.assert_not_called()
    def test_declined_auth_denied(self):
        store=Mock()
        with self.assertRaises(ValueError):
            x.auth_proof(self.root,store,'REVOKE',lambda _:False,Mock(),Mock(),lambda:x.BASE.replace(hour=20))
        store.read.assert_not_called()
    def test_auth_proof_holds_owner_lock(self):
        def prove(*args,**kw):
            with (self.root/'owner.lock').open('rb') as lock:
                with self.assertRaises(BlockingIOError):fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return dict(vault_changed=False)
        with patch.object(x.e,'lifecycle_evidence',side_effect=prove):
            r=x.auth_proof(self.root,Mock(),'EXPIRY',lambda _:True,Mock(),Mock(),lambda:x.BASE.replace(hour=20))
        self.assertFalse(r['vault_changed'])
    def test_bounded_monitor(self):
        receipt=dict(sample_epoch_ms=10,samples=1,state='FRESH',android_delivery_verified=False)
        emit=Mock();pause=Mock()
        with patch.object(x.operator,'receipt',return_value=receipt):
            x.monitor_watch(self.root,emit,pause)
        self.assertEqual(emit.call_count,8);self.assertEqual(pause.call_count,7)
        self.assertFalse(emit.call_args.args[0]['android_delivery_verified'])
    def test_empty_readiness(self):
        r=x.gate_audit(self.root)
        self.assertEqual((r['verified_checks'],r['eligible_days'],r['percent']),(8,0,66.67))
        self.assertFalse(r['promotion'])
    def test_threshold_never_promotes(self):
        with patch.object(x,'daily_evidence',return_value=dict(eligible=dict(days=3),required_days=3,days_threshold_met=True)):
            r=x.gate_audit(self.root)
        self.assertTrue(r['threshold_observed']);self.assertEqual(r['verified_checks'],8)
    def test_history_no_paper_credit(self):
        with patch.object(x,'audit',return_value=dict(status='PASS',rows=123)):
            r=x.history_check(self.root)
        self.assertFalse(r['acquisition']);self.assertFalse(r['paper_session_credit'])
    def test_evolve_not_selected(self):
        r=x.evolve_check(self.root)
        self.assertEqual(r['eligible_days'],0);self.assertFalse(r['weights_changed'])
        self.assertFalse(r['independent_holdout_proven'])
    def test_active_worker_blocks_daily_and_evolve(self):
        with (self.root/'owner.lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            for fn in (x.daily_evidence,x.gate_audit,x.evolve_check):
                with self.assertRaises(BlockingIOError):fn(self.root)
