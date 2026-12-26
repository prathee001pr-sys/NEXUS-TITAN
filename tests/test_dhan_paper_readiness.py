from datetime import datetime,timedelta
import fcntl
import multiprocessing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from nexus_titan.operations import dhan_auth_lifecycle as a, dhan_readiness as r
from test_dhan_session_watch import sample, at, w


class Auth(TestCase):
    def setUp(self):
        self.t=datetime(2026,12,23,11,0,tzinfo=a.feed.IST)
        self.profile=dict(dhanClientId="123",tokenValidity="23/12/2026 11:04",dataPlan="Active",dataValidity="2027-01-01")
        self.responses=[self.profile,a.feed.ProfileDenied(401),dict(self.profile,tokenValidity="24/12/2026 11:00")]
    def call(self,mode,advance,answers=None,new="fresh",authorized=True):
        def act(mode,expiry):
            self.t+=timedelta(seconds=advance)
        with patch.object(a.feed,"_read",side_effect=answers or self.responses) as read:
            value=a.prove(mode,"123","old",act,lambda:new,clock=lambda:self.t,authorized=authorized)
            self.assertEqual(read.call_count,3)
            self.assertEqual([row.args[0] for row in read.call_args_list],["profile"]*3)
            return value
    def test_expiry(self):
        self.assertEqual(self.call("EXPIRY",245)["old_rejected_http"],401)
    def test_revoke(self):
        self.assertTrue(self.call("REVOKE",15)["owner_attested_revoke"])
    def test_early_expiry(self):
        with self.assertRaises(Exception):self.call("EXPIRY",100)
    def test_late_revoke(self):
        with self.assertRaises(Exception):self.call("REVOKE",245)
    def test_denial_not_network_failure(self):
        for error in (TimeoutError(),a.feed.ProfileDenied(429),a.feed.ProfileDenied(500),self.profile):
            with self.assertRaises(Exception):self.call("REVOKE",0,[self.profile,error])
    def test_wrong_new_owner(self):
        with self.assertRaises(Exception):self.call("REVOKE",0,[self.profile,a.feed.ProfileDenied(401),dict(self.profile,dhanClientId="999")])
    def test_same_token(self):
        with self.assertRaises(Exception):self.call("REVOKE",0,new="old")
    def test_no_consent(self):
        with self.assertRaises(Exception):self.call("REVOKE",0,authorized=False)
    def test_http_profile_status_redaction(self):
        with patch.object(a.feed,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=401
            with self.assertRaises(a.feed.ProfileDenied) as result:a.feed._read("profile","123","old")
            self.assertEqual(result.exception.args,(401,))
            response.read.assert_not_called()
            conn.return_value.close.assert_called_once()


def crashed_worker(root,ready):
    with (root/"owner.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        j=w.Journal(w.current(root))
        for i in range(1,5):
            j.observe(sample(i))
        ready.send(True)
        ready.close()
        # Parent kills only this isolated fixture process.
        while True:
            import time
            time.sleep(1)


class Ops(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.folder=self.root/at(0).date().isoformat()
        self.folder.mkdir()
        (self.root/"latest").write_text(self.folder.name)
        (self.root/"owner.lock").touch()
    def test_actual_worker_process_loss(self):
        ctx=multiprocessing.get_context("fork")
        parent,child=ctx.Pipe(duplex=False)
        proc=ctx.Process(target=crashed_worker,args=(self.root,child))
        proc.start();child.close()
        try:
            self.assertTrue(parent.poll(10))
            self.assertTrue(parent.recv())
            self.assertEqual(r.pulse.snapshot(self.root,lambda:at(8))["state"],"FRESH")
            with self.assertRaises(BlockingIOError):r.inspect_interrupted(self.root)
            proc.kill();proc.join(10)
            self.assertFalse(proc.is_alive())
            x=r.inspect_interrupted(self.root)
            self.assertEqual((x["prefix_replay"],x["samples"],x["units"]),("PASS",4,10))
            self.assertFalse(x["restart_allowed"])
            self.assertIsNone(x["net"])
            self.assertEqual(r.pulse.snapshot(self.root,lambda:at(8))["state"],"INTERRUPTED")
            with patch.object(w,"now",return_value=at(8)), patch("sys.stdin.isatty",return_value=True), patch("sys.stdout.isatty",return_value=True), patch("builtins.input") as prompt:
                with self.assertRaises(Exception):w.launch(self.root)
                prompt.assert_not_called()
            self.assertFalse((self.folder/"STOP").exists())
            with self.assertRaises(Exception):w.read(self.folder,True)
        finally:
            if proc.is_alive():proc.kill()
            proc.join(10);parent.close();proc.close()
    def test_incomplete_not_session(self):
        j=w.Journal(self.folder)
        j.observe(sample(1));j.db.close()
        self.assertEqual(r.sessions(self.root)["eligible_days"],0)
    def test_partial_session(self):
        j=w.Journal(self.folder)
        for i in range(1,9):j.observe(sample(i))
        j.finish(dict(status="STOPPED",stage="SESSION_END",retries=0))
        x=r.sessions(self.root)
        self.assertEqual(x["eligible_days"],0)
        self.assertEqual(x["sessions"][0]["replay"],"PASS")
    def test_full_session(self):
        j=w.Journal(self.folder)
        for i in range(375):
            j.observe(sample(i+1,rising=(),second=60*i-2700))
        j.finish(dict(status="STOPPED",stage="SESSION_END",retries=0))
        x=r.sessions(self.root)
        self.assertEqual(x["eligible_days"],1)
        self.assertEqual(x["sessions"][0]["minutes_observed"],375)
        self.assertEqual(x["sessions"][0]["intervals_over_5s"],374)
    def test_completed_not_interrupted(self):
        j=w.Journal(self.folder)
        j.observe(sample(1))
        j.finish(dict(status="HALTED",stage="EMERGENCY",retries=0))
        with self.assertRaises(Exception):r.inspect_interrupted(self.root)
