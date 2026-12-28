from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import fcntl
import ssl

from nexus_titan.operations import dhan_research333 as r, dhan_runtime319 as runtime
from test_dhan_session_watch import sample, w, at


def trade(movement, spread=100, slip=100, fees=200):
    gross=movement-spread-slip
    return dict(movement=movement,spread=spread,slip=slip,gross=gross,fees=fees,net=gross-fees)


class Economics(TestCase):
    def test_loss_decomposition(self):
        rows=[trade(n) for n in (500,400,300,100,-100)]
        x=r.costs(rows)
        self.assertEqual(x["closed"],5)
        self.assertEqual(x["classes"],dict(NET_WIN=1,NET_FLAT=1,FEES_ERASED_GROSS_PROFIT=1,
                         EXECUTION_COST_ERASED_MOVEMENT=1,NONPOSITIVE_MOVEMENT=1))
        self.assertEqual(x["cost_hurdle_paise"],2000)
        self.assertEqual(x["net"],-800)

    def test_no_trades(self):
        self.assertIsNone(r.costs([])["movement_to_cost_ratio"])

    def test_tamper_arithmetic(self):
        with self.assertRaises(ValueError):
            r.costs([dict(trade(400),net=999)])

    def day(self,day,eligible=True,valid=True):
        return dict(day=day,eligible=eligible,policies={k:dict(valid=valid,net=1,closed=1,
            wins=1,fees=1,drawdown=2,halted=False) for k in r.POLICIES})

    def test_common_dates_only(self):
        a=self.day("2026-12-22")
        b=self.day("2026-12-23")
        b["policies"]["joint"]["valid"]=False
        c=r.policy_totals([a,b])
        self.assertEqual(c["common_days"],1)
        self.assertEqual(c["excluded_days"],1)
        self.assertEqual(c["policies"]["joint"]["delta_paise"],0)

    def test_split_eligible_only(self):
        a=[self.day("2026-12-22"),self.day("2026-12-23"),
           self.day("2026-12-24",False),self.day("2026-12-28")]
        x=r.cohorts(a)
        self.assertEqual(x["earlier_eligible"]["dates"],["2026-12-22","2026-12-23"])
        self.assertEqual(x["final_eligible"]["dates"],["2026-12-28"])
        self.assertEqual(x["partial"]["common_days"],1)
        self.assertFalse(x["independent_holdout_proven"])
        self.assertFalse(x["promotion"])
        self.assertFalse(x["policy_selected"])

    def test_no_split_for_partial_days(self):
        x=r.cohorts([self.day(str(n),False) for n in range(5)])
        self.assertIsNone(x["final_eligible"])
        self.assertFalse(x["chronological_split_available"])


class Journal(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/"owner.lock").touch()
        self.folder=self.root/at(0).date().isoformat()
        self.folder.mkdir()
        (self.root/"latest").write_text(self.folder.name)

    def make(self,n=14,finish=True):
        j=w.Journal(self.folder)
        for i in range(1,n+1):
            j.observe(sample(i))
        if finish:
            j.finish(dict(status="STOPPED",stage="SESSION_END",retries=0))
        else:
            j.db.close()

    def test_replay_reference_parity(self):
        self.make()
        x=r.report(self.root)
        self.assertEqual(x["excluded_days"],[])
        self.assertEqual(x["partial"]["economics"]["closed"],1)
        self.assertEqual(x["partial"]["economics"]["net"],x["comparisons"]["partial"]["policies"]["reference"]["net_paise"])
        self.assertEqual(x["eligible"]["days"],0)
        self.assertFalse(x["predictive_edge_proven"])

    def test_comparison_error_preserves_realized_economics(self):
        self.make()
        with patch.object(r.review,"evaluate",side_effect=ValueError("fixture")):
            x=r.report(self.root)
        self.assertEqual(x["excluded_days"],[])
        self.assertEqual(x["comparison_unverified_days"],[self.folder.name])
        self.assertEqual(x["partial"]["economics"]["closed"],1)
        self.assertIsNone(x["comparisons"]["partial"]["policies"]["reference"]["net_paise"])

    def test_unresolved_candidate_not_zero(self):
        self.make(8)
        x=r.report(self.root)
        self.assertEqual(x["partial"]["economics"]["closed"],1)
        self.assertEqual(x["comparisons"]["partial"]["common_days"],0)
        self.assertIsNone(x["comparisons"]["partial"]["policies"]["reference"]["net_paise"])

    def test_interrupted_excluded(self):
        self.make(4,False)
        x=r.report(self.root)
        self.assertEqual(x["excluded_days"],[self.folder.name])
        self.assertEqual(x["partial"]["days"],0)

    def test_lock(self):
        with (self.root/"owner.lock").open("rb") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                r.report(self.root)
            with self.assertRaises(BlockingIOError):
                r.next_check(self.root)

    def test_next_weekday_no_permit(self):
        self.make()
        t=datetime(2026,12,25,16,tzinfo=runtime.feed.IST)
        with patch.object(runtime,"dependency",return_value="1.7.0"):
            x=r.next_check(self.root,lambda:t)
        self.assertEqual(x["candidate_day"],"2026-12-28")
        self.assertEqual(x["prior"],"PRIOR_FLAT_REPLAY_PASS")
        self.assertFalse(x["exchange_calendar_verified"])
        self.assertFalse(x["launch_permit"])

    def test_monitor_no_delivery_claim(self):
        with patch.object(r.op,"receipt",return_value=dict(paper_only=True,broker_orders=0,state="BLOCKED")):
            x=r.monitor_check(self.root)
        self.assertTrue(x["attention_required"])
        self.assertFalse(x["android_delivery_verified"])
        self.assertFalse(x["restart_allowed"])


class PreflightRetry(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.t=datetime(2026,12,29,9,5,tzinfo=runtime.feed.IST)
        self.until=self.t.replace(hour=22)
        self.store=Mock()
        self.store.read.return_value=dict(state="ACTIVE",client="123",token="fixture")
        self.pause=Mock()

    def call(self,errors):
        with patch.object(runtime.auth,"profile",side_effect=errors) as p:
            try:
                return runtime.credentials(self.root,self.store,self.t,"full",lambda:self.t,self.pause)
            finally:
                self.calls=p.call_count

    def test_retry_read_only(self):
        self.assertEqual(self.call([TimeoutError(),(self.t,self.until,self.until)]),("123","fixture"))
        self.assertEqual(self.calls,2)
        self.pause.assert_called_once_with(2)

    def test_http_503(self):
        self.assertEqual(self.call([runtime.feed.ProfileDenied(503),(self.t,self.until,self.until)]),("123","fixture"))
        self.assertEqual(self.calls,2)

    def test_denials_no_retry(self):
        for error in (runtime.feed.ProfileDenied(401),runtime.feed.ProfileDenied(429),
                      ssl.SSLCertVerificationError(),ValueError()):
            with self.assertRaises(runtime.auth.Diagnostic):
                self.call([error])
            self.assertEqual(self.calls,1)
        self.pause.assert_not_called()

    def test_double_failure(self):
        with self.assertRaises(runtime.auth.Diagnostic):
            self.call([TimeoutError(),TimeoutError()])
        self.assertEqual(self.calls,2)

    def test_cutoff_during_wait(self):
        start=self.t
        def pause(seconds):
            self.t=self.t.replace(hour=9,minute=15)
        with patch.object(runtime.auth,"profile",side_effect=TimeoutError()) as p:
            with self.assertRaises(runtime.auth.Diagnostic):
                runtime.credentials(self.root,self.store,start,"full",lambda:self.t,pause)
            p.assert_called_once()
