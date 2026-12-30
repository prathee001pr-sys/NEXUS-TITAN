from datetime import date
from unittest import TestCase
from unittest.mock import patch,Mock
import json
import ssl

from nexus_titan.operations import telegram_research_tg01 as x

# Deliberately fake credentials, never a live credential.
FAKE="123456:"+("X"*32)
NOTE="NIFTY 25000 CE EXP 2027-01-07 ABOVE 47 SL 42 TARGETS 52/55/60/70"
TODAY=date(2026,12,31)

def parse(text=NOTE,origin="SYNTHETIC"):return x.parse_independent_example(text,origin=origin,as_of=TODAY)

class Probe(TestCase):
    def mock(self,status=200,data=None):
        conn=Mock();resp=conn.getresponse.return_value;resp.status=status
        resp.read.return_value=json.dumps(data if data is not None else {"ok":True,"result":{"id":12345,"is_bot":True,"username":"private"}}).encode()
        return conn,Mock(return_value=conn)
    def test_auth_only_fixed_host_and_path(self):
        conn,f=self.mock()
        self.assertEqual(x.bot_probe(FAKE,connection_factory=f),"PASS")
        self.assertEqual(f.call_args.args,("api.telegram.org",443))
        c=f.call_args.kwargs["context"]
        self.assertEqual(c.verify_mode,ssl.CERT_REQUIRED);self.assertTrue(c.check_hostname)
        self.assertIsNone(c.keylog_filename)
        self.assertEqual(conn.request.call_args.args,("POST","/bot"+FAKE+"/getMe"))
        conn.close.assert_called_once()
    def test_reject_url_injection_before_network(self):
        f=Mock()
        for bad in ("",FAKE+"/sendMessage",FAKE+"\n","https://evil.invalid",FAKE+"?x=y"):
            self.assertEqual(x.bot_probe(bad,connection_factory=f),"INVALID_TOKEN_FORMAT")
        f.assert_not_called()
    def test_no_redirect_following(self):
        conn,f=self.mock(302)
        self.assertEqual(x.bot_probe(FAKE,connection_factory=f),"HTTP_BLOCKED")
        conn.request.assert_called_once()
    def test_auth_rejected(self):
        for status in (401,403):
            conn,f=self.mock(status)
            self.assertEqual(x.bot_probe(FAKE,connection_factory=f),"AUTH_REJECTED")
    def test_rate_limit_no_retry(self):
        conn,f=self.mock(429);self.assertEqual(x.bot_probe(FAKE,connection_factory=f),"RATE_LIMITED")
        conn.request.assert_called_once()
    def test_bounded_response(self):
        conn,f=self.mock();conn.getresponse.return_value.read.return_value=b"x"*(x.MAX_BODY+1)
        self.assertEqual(x.bot_probe(FAKE,connection_factory=f),"INVALID_RESPONSE")
    def test_nonbot_and_invalid_json(self):
        conn,f=self.mock(data={"ok":True,"result":{"id":42,"is_bot":False}})
        self.assertEqual(x.bot_probe(FAKE,connection_factory=f),"INVALID_RESPONSE")
        conn.getresponse.return_value.read.return_value=b"not json"
        self.assertEqual(x.bot_probe(FAKE,connection_factory=f),"TRANSPORT_OR_RESPONSE_BLOCKED")
    def test_error_does_not_echo_token(self):
        conn,f=self.mock();conn.request.side_effect=RuntimeError(FAKE)
        self.assertEqual(x.bot_probe(FAKE,connection_factory=f),"TRANSPORT_OR_RESPONSE_BLOCKED");conn.close.assert_called_once()
    def test_no_interactive_secret_echo_fallback(self):
        with patch.object(x.sys,"argv",["tg","--telegram-bot-check"]),patch.object(x.sys.stdin,"isatty",return_value=False),patch.object(x.getpass,"getpass") as gp:
            self.assertEqual(x.main(),1);gp.assert_not_called()

class Format(TestCase):
    def test_explicit_note(self):
        q=parse();self.assertEqual(q.trigger_paise,4700);self.assertEqual(q.stop_paise,4200)
        self.assertEqual(q.targets_paise,(5200,5500,6000,7000));self.assertFalse(q.trade_authorized)
    def test_reject_telegram_origin(self):
        for origin in ("TELEGRAM","CHANNEL_EXPORT","TELEGRAM_OWNER","UNKNOWN"):
            with self.assertRaises(PermissionError):parse(origin=origin)
    def test_missing_expiry_sl_and_extra_instruction(self):
        for note in (NOTE.replace(" EXP 2027-01-07",""),NOTE.replace(" SL 42",""),NOTE+" BUY NOW",NOTE+"\n"):
            with self.assertRaises(ValueError):parse(note)
    def test_invalid_or_past_expiry(self):
        for expiry in ("2026-12-30","2027-02-30"):
            with self.assertRaises(ValueError):parse(NOTE.replace("2027-01-07",expiry))
    def test_inconsistent_numbers(self):
        for note in (NOTE.replace("SL 42","SL 48"),NOTE.replace("52/55","45/55"),NOTE.replace("52/55","52/52")):
            with self.assertRaises(ValueError):parse(note)
    def test_demo_no_market_or_network_claim(self):
        d=x.demo();self.assertTrue(d["synthetic_only"]);self.assertFalse(d["bot_network_used"])
        self.assertFalse(d["profitability_verified"]);self.assertFalse(d["market_contract_verified"])
    def test_plan_channel_and_ai_blocked(self):
        p=x.plan();self.assertFalse(p["telegram_content_ai_use"]);self.assertFalse(p["channel_history_access"])
        self.assertFalse(p["auto_trade"]);self.assertFalse(p["bot_authenticated"])
