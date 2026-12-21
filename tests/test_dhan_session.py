from datetime import datetime
from unittest import TestCase
from unittest.mock import patch
import io
import warnings
from nexus_titan.data import dhan_session as ds


class ProfileTests(TestCase):
    def setUp(self):
        self.profile = dict(dhanClientId=123, tokenValidity="22/12/2026 01:00",
                            dataPlan="Active", dataValidity="2026-12-23T00:00:00+05:30")
        p = patch.object(ds.feed, "_read", return_value=self.profile)
        self.read = p.start()
        self.addCleanup(p.stop)

    def run_check(self, **changes):
        self.profile.update(changes)
        return ds.inspect_session("123", "fixture", authorized=True,
                                  clock=lambda: datetime(2026, 12, 21, 22, tzinfo=ds.feed.IST))

    def test_after_hours(self):
        self.assertEqual(self.run_check(), "ACCOUNT_MATCH_DATA_ACTIVE")
        self.read.assert_called_once_with("profile", "123", "fixture")

    def test_consent(self):
        for flag in (False, 1, "yes", None):
            self.assertEqual(ds.inspect_session("123", "fixture", authorized=flag), "APPROVAL_REQUIRED")
        self.read.assert_not_called()

    def test_bad_input(self):
        for v in ("", "a\nb", "a"*4097, None, True):
            self.assertEqual(ds.inspect_session("123", v, authorized=True), "INVALID_INPUT")
        self.read.assert_not_called()

    def test_wrong_id(self):
        self.assertEqual(self.run_check(dhanClientId="124"), "ACCOUNT_MISMATCH")

    def test_token_boundary(self):
        self.assertEqual(self.run_check(tokenValidity="21/12/2026 22:00"), "TOKEN_EXPIRED")

    def test_plan_boundary(self):
        self.assertEqual(self.run_check(dataValidity="2026-12-21T16:30:00Z"), "PROFILE_VALIDITY_UNCONFIRMED")

    def test_inactive(self):
        self.assertEqual(self.run_check(dataPlan="Inactive", dataValidity=None), "ACCOUNT_MATCH_DATA_INACTIVE")

    def test_unknown(self):
        self.assertEqual(self.run_check(dataPlan="unexpected"), "ACCOUNT_MATCH_DATA_UNKNOWN")

    def test_missing(self):
        self.profile.clear()
        self.assertEqual(self.run_check(), "PROFILE_VALIDITY_UNCONFIRMED")

    def test_redaction(self):
        self.read.side_effect = ValueError("fixture")
        self.assertEqual(self.run_check(), "PROFILE_REQUEST_FAILED")

    def test_noninteractive(self):
        with patch("sys.argv", ["profile"]), patch("sys.stdin", io.StringIO()):
            self.assertEqual(ds.main(), 2)
        self.read.assert_not_called()

    def test_no_echo_fallback(self):
        def fallback(*args):
            warnings.warn("cannot hide", ds.getpass.GetPassWarning)
        with patch("sys.argv", ["profile"]), patch("sys.stdin.isatty", return_value=True), \
             patch("sys.stdout.isatty", return_value=True), patch("resource.setrlimit"), patch("builtins.print"), \
             patch("builtins.input", return_value="CHECK"), patch.object(ds.getpass,"getpass",fallback):
            self.assertEqual(ds.main(), 2)
        self.read.assert_not_called()
