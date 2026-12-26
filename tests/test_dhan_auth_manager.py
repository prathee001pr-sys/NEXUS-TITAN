from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch,Mock
import os

from nexus_titan.operations import dhan_auth_manager as a


class AuthManager(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)/"private"
        self.store=a.Store(self.root)
        self.t=datetime(2026,12,26,6,0,tzinfo=a.feed.IST)
        self.old=dict(dhanClientId="123",tokenValidity="26/12/2026 11:00",dataPlan="Active",dataValidity="2027-01-01")
        self.new=dict(self.old,tokenValidity="27/12/2026 06:00")
        self.response=dict(dhanClientId="123",accessToken="new.fixture",expiryTime="2026-12-27T06:00:00")
    def clock(self):return self.t
    def imported(self):self.store.activate("123","old.fixture","WEB")
    def test_no_configuration(self):
        self.assertEqual(a.health(self.store)["state"],"NOT_CONFIGURED")
    def test_import(self):
        with patch.object(a.feed,"_read",return_value=self.old):
            x=a.import_web(self.store,"123","old.fixture",clock=self.clock)
        self.assertEqual(x["state"],"PROFILE_ACTIVE")
        self.assertNotIn("old.fixture",str(x))
        self.assertEqual(self.root.stat().st_mode&0o777,0o700)
        self.assertEqual((self.root/"token.json").stat().st_mode&0o777,0o600)
    def test_unsafe_permissions(self):
        self.imported()
        (self.root/"token.json").chmod(0o644)
        with self.assertRaises(Exception):self.store.read()
    def test_root_symlink(self):
        target=self.root.parent/"real"
        target.mkdir(mode=0o700)
        self.root.symlink_to(target,target_is_directory=True)
        with self.assertRaises(Exception):self.store.read()
    def test_token_symlink(self):
        self.imported()
        p=self.root/"token.json"
        p.unlink()
        p.symlink_to(self.root.parent/"other")
        with self.assertRaises(Exception):self.store.block()
    def test_callback(self):
        self.assertEqual(a.callback_id(a.CALLBACK+"?tokenId=abc"),"abc")
        for u in ("https://example.com/?tokenId=abc",a.CALLBACK+"?tokenId=a&tokenId=b",
                  a.CALLBACK+"?tokenId=a#fragment",a.CALLBACK+"?tokenId=",
                  a.CALLBACK.replace("127.0.0.1","127.0.0.1.evil.test")+"?tokenId=a"):
            with self.assertRaises(Exception):a.callback_id(u)
    def test_oauth(self):
        with patch.object(a,"call",side_effect=[dict(status="success",consentAppId="fixture"),self.response]) as req,patch.object(a.feed,"_read",return_value=self.new):
            out=a.oauth(self.store,"123","key.fixture","secret.fixture",lambda u:a.CALLBACK+"?tokenId=fixture",clock=self.clock)
        self.assertEqual([c.args[0] for c in req.call_args_list],["consent","consume"])
        self.assertEqual(self.store.read()["origin"],"OAUTH")
        self.assertNotIn("new.fixture",str(out))
        self.assertNotIn("secret.fixture",(self.root/"token.json").read_text())
    def test_oauth_bad_callback_no_consume(self):
        self.imported()
        with patch.object(a,"call",return_value=dict(status="success",consentAppId="fixture")) as req:
            with self.assertRaises(Exception):a.oauth(self.store,"123","key","secret",lambda u:"https://wrong.test/?tokenId=a",clock=self.clock)
        self.assertEqual(req.call_count,1)
        self.assertEqual(self.store.read()["state"],"ACTIVE")
    def test_oauth_timeout_blocks(self):
        self.imported()
        with patch.object(a,"call",side_effect=[dict(status="success",consentAppId="fixture"),TimeoutError()]):
            with self.assertRaises(Exception):a.oauth(self.store,"123","key","secret",lambda u:a.CALLBACK+"?tokenId=a",clock=self.clock)
        self.assertEqual(self.store.read(),{"state":"REAUTH_REQUIRED"})
    def test_renew(self):
        self.imported()
        with patch.object(a,"call",return_value=self.response),patch.object(a.feed,"_read",side_effect=[self.old,self.new,a.feed.ProfileDenied(401)]):
            x=a.renew(self.store,clock=self.clock,authorized=True)
        self.assertEqual(x["old_rejected_http"],401)
        self.assertEqual(self.store.read()["token"],"new.fixture")
    def test_renew_failure_blocks(self):
        self.imported()
        with patch.object(a,"call",side_effect=TimeoutError()),patch.object(a.feed,"_read",return_value=self.old):
            with self.assertRaises(Exception):a.renew(self.store,clock=self.clock,authorized=True)
        self.assertEqual(self.store.read(),{"state":"REAUTH_REQUIRED"})
    def test_renew_wrong_account_blocks(self):
        self.imported()
        with patch.object(a,"call",return_value=dict(self.response,dhanClientId="999")),patch.object(a.feed,"_read",return_value=self.old):
            with self.assertRaises(Exception):a.renew(self.store,clock=self.clock,authorized=True)
        self.assertEqual(self.store.read(),{"state":"REAUTH_REQUIRED"})
    def test_no_oauth_renew(self):
        self.store.activate("123","old.fixture","OAUTH")
        with patch.object(a,"call") as req:
            with self.assertRaises(Exception):a.renew(self.store,clock=self.clock,authorized=True)
            req.assert_not_called()
    def test_no_consent(self):
        self.imported()
        with patch.object(a,"call") as req:
            with self.assertRaises(Exception):a.renew(self.store,clock=self.clock)
            req.assert_not_called()
    def test_expired_no_renew(self):
        self.imported()
        with patch.object(a.feed,"_read",return_value=dict(self.old,tokenValidity="25/12/2026 11:00")),patch.object(a,"call") as req:
            with self.assertRaises(Exception):a.renew(self.store,clock=self.clock,authorized=True)
            req.assert_not_called()
    def test_coverage(self):
        self.imported()
        with patch.object(a.feed,"_read",return_value=self.old):
            with self.assertRaises(Exception):a.managed_credentials(self.store,self.t,clock=self.clock)
        with patch.object(a.feed,"_read",return_value=self.new):
            self.assertEqual(a.managed_credentials(self.store,self.t,clock=self.clock),("123","old.fixture"))
    def test_http_fixed_no_redirect(self):
        with patch.object(a,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=302
            with self.assertRaises(Exception):a.call("consent",headers={"app_id":"key","app_secret":"secret"},params={"client_id":"123"})
            conn.assert_called_once_with("auth.dhan.co",timeout=10)
            response.read.assert_not_called()
            conn.return_value.close.assert_called_once()
            with self.assertRaises(Exception):a.call("orders",headers={})
    def test_response_expiry_mismatch(self):
        with patch.object(a.feed,"_read",return_value=self.new):
            with self.assertRaises(Exception):a.response_token("123",dict(self.response,expiryTime="2026-12-26T06:00:00"),self.clock)

    def test_managed_start_denies_before_journal_creation(self):
        sessions=self.root.parent/"sessions"
        sessions.mkdir()
        failure=Mock(side_effect=ValueError("TOKEN_NOT_AVAILABLE"))
        monday=datetime(2026,12,28,9,0,tzinfo=a.feed.IST)
        with patch.object(a.w,"now",return_value=monday),patch("sys.stdin.isatty",return_value=True),patch("sys.stdout.isatty",return_value=True),patch("builtins.input",side_effect=["SIM","25000","63000"]),patch.object(a.w.os,"fork") as fork:
            with self.assertRaises(Exception):a.w.launch(sessions,credential_loader=failure)
            failure.assert_called_once_with(monday)
            fork.assert_not_called()
            self.assertFalse((sessions/"latest").exists())

    def test_alternate_renewal_envelope(self):
        self.imported()
        response=dict(token="new.fixture",expiryTime="2026-12-27T06:00:00",createTime="ignored")
        with patch.object(a,"call",return_value=response),patch.object(a.feed,"_read",side_effect=[self.old,self.new,a.feed.ProfileDenied(401)]):
            out=a.renew(self.store,clock=self.clock,authorized=True)
        self.assertTrue(out["renewal_verified"])
        self.assertEqual(self.store.read()["token"],"new.fixture")
    def test_alternate_never_skips_profile_owner(self):
        self.imported()
        with patch.object(a,"call",return_value={"token":"new.fixture"}),patch.object(a.feed,"_read",side_effect=[self.old,dict(self.new,dhanClientId="999")]):
            with self.assertRaises(a.Diagnostic) as e:a.renew(self.store,clock=self.clock,authorized=True)
        self.assertEqual(e.exception.public()["stage"],"PROFILE_AFTER")
        self.assertEqual(self.store.read(),{"state":"REAUTH_REQUIRED"})
    def test_conflicting_aliases(self):
        with self.assertRaises(a.Diagnostic) as e:a.response_token("123",{"token":"first","accessToken":"second"},self.clock,renewal=True)
        self.assertEqual(e.exception.public()["reason"],"CONFLICTING_TOKEN_FIELDS")
        self.assertNotIn("first",str(e.exception.public()))
    def test_missing_token_fields_redacted(self):
        with self.assertRaises(a.Diagnostic) as e:a.response_token("123",{"secret-provider-value":"private.token"},self.clock,renewal=True)
        self.assertEqual(e.exception.public()["reason"],"MISSING_TOKEN")
        self.assertNotIn("private.token",str(e.exception.public()))
        self.assertNotIn("secret-provider-value",str(e.exception.public()))
    def test_nonextended_token_kept_but_not_verified(self):
        self.imported()
        with patch.object(a,"call",return_value={"token":"new.fixture"}),patch.object(a.feed,"_read",side_effect=[self.old,self.old,a.feed.ProfileDenied(401)]):
            out=a.renew(self.store,clock=self.clock,authorized=True)
        self.assertFalse(out["renewal_verified"])
        self.assertEqual(self.store.read()["token"],"new.fixture")
    def test_same_token_no_renewal_evidence(self):
        self.imported()
        with patch.object(a,"call",return_value={"token":"old.fixture"}),patch.object(a.feed,"_read",side_effect=[self.old,self.new]) as read:
            out=a.renew(self.store,clock=self.clock,authorized=True)
        self.assertFalse(out["renewal_verified"])
        self.assertEqual(read.call_count,2)
    def test_http_diagnostic(self):
        with patch.object(a,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=405
            with self.assertRaises(a.Diagnostic) as e:a.call("renew",headers={"access-token":"private.fixture"})
            self.assertEqual(e.exception.public(),{"stage":"RENEW_HTTP","reason":"HTTP_STATUS","http":405})
            response.read.assert_not_called()
    def test_response_json_diagnostic(self):
        with patch.object(a,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=200
            response.read.return_value=b"private.fixture"
            with self.assertRaises(a.Diagnostic) as e:a.call("renew",headers={})
            self.assertEqual(e.exception.public(),{"stage":"RENEW_HTTP","reason":"JSON_SCHEMA","http":200})
    def test_timeout_diagnostic_and_no_retry(self):
        self.imported()
        with patch.object(a,"call",side_effect=TimeoutError("private.fixture")) as req,patch.object(a.feed,"_read",return_value=self.old):
            with self.assertRaises(a.Diagnostic) as e:a.renew(self.store,clock=self.clock,authorized=True)
        self.assertEqual(e.exception.public(),{"stage":"RENEW_HTTP","reason":"TIMEOUT"})
        self.assertEqual(req.call_count,1)
        self.assertEqual(self.store.read(),{"state":"REAUTH_REQUIRED"})
    def test_plan_due_but_no_auto(self):
        self.imported()
        with patch.object(a.feed,"_read",return_value=self.old),patch.object(a,"call") as req:
            out=a.plan(self.store,self.clock)
            self.assertEqual(out["plan"],"OWNER_RENEWAL_ELIGIBLE")
            self.assertFalse(out["schedule_enabled"])
            req.assert_not_called()
    def test_plan_fresh_not_due(self):
        self.imported()
        with patch.object(a.feed,"_read",return_value=self.new):
            self.assertEqual(a.plan(self.store,self.clock)["plan"],"NOT_DUE")
    def test_plan_blocked(self):
        self.store.block()
        with patch.object(a.feed,"_read") as req:
            self.assertEqual(a.plan(self.store,self.clock)["plan"],"REAUTH_REQUIRED")
            req.assert_not_called()
    def test_probe_not_saved(self):
        self.store.block()
        with patch.object(a.feed,"_read",return_value=self.old):
            out=a.probe_web("123","fixture",self.clock)
        self.assertFalse(out["stored"])
        self.assertEqual(self.store.read(),{"state":"REAUTH_REQUIRED"})
    def test_probe_denied_status(self):
        with patch.object(a.feed,"_read",side_effect=a.feed.ProfileDenied(401)):
            with self.assertRaises(a.Diagnostic) as e:a.probe_web("123","fixture",self.clock)
        self.assertEqual(e.exception.public(),{"stage":"PROFILE_HEALTH","reason":"HTTP_STATUS","http":401})

    def test_plan_not_inside_market_window(self):
        self.imported()
        self.t=datetime(2026,12,28,12,0,tzinfo=a.feed.IST)
        p=dict(self.old,tokenValidity="28/12/2026 13:00",dataValidity="2027-01-01")
        with patch.object(a.feed,"_read",return_value=p),patch.object(a,"call") as req:
            self.assertEqual(a.plan(self.store,self.clock)["plan"],"WAIT_OUTSIDE_MARKET_WINDOW")
            req.assert_not_called()
    def test_duplicate_json_keys_rejected(self):
        with patch.object(a,"HTTPSConnection") as conn:
            response=conn.return_value.getresponse.return_value
            response.status=200
            response.read.return_value=b'{"token":"first","token":"second"}'
            with self.assertRaises(a.Diagnostic) as e:a.call("renew",headers={})
            self.assertEqual(e.exception.public()["reason"],"JSON_SCHEMA")
