"""TG01: Telegram bot identity probe and independent synthetic call-format tests.

No chat retrieval, forwarding, message sending, content indexing, AI training,
broker integration or automatic trading. Only getMe can contact Telegram.
"""
from dataclasses import dataclass, asdict
from datetime import date
from decimal import Decimal
import getpass
from http.client import HTTPSConnection
import json
import os
import re
import ssl
import sys
import warnings

TOKEN=re.compile(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,128}\Z")
HOST="api.telegram.org"
MAX_BODY=32768
PRICE=r"[0-9]{1,7}(?:\.[0-9]{1,2})?"
# Deliberately narrow explicit format, no free-text interpretation.
CALL=re.compile(rf"(NIFTY|BANKNIFTY|SENSEX) ([1-9][0-9]{{2,5}}) (CE|PE) EXP (\d{{4}}-\d{{2}}-\d{{2}}) ABOVE ({PRICE}) SL ({PRICE}) TARGETS ({PRICE}(?:/{PRICE}){{0,4}})\Z")

def plan():
    return dict(stage="TG01",bot_identity_probe_available=True,bot_authenticated=False,
                channel_content_ingestion="BLOCKED_PENDING_PLATFORM_AND_CONTENT_RIGHTS_REVIEW",
                owner_or_member="UNCONFIRMED",explicit_scope_consent_verified=False,
                telegram_content_ai_use=False,channel_history_access=False,
                alert_delivery_verified=False,auto_trade=False,broker_orders=0)

@dataclass(frozen=True,slots=True)
class Call:
    instrument: str
    strike: int
    side: str
    expiry: str
    trigger_paise: int
    stop_paise: int
    targets_paise: tuple[int,...]
    origin: str
    research_only: bool=True
    trade_authorized: bool=False

def parse_independent_example(text,*,origin,as_of):
    """Synthetic or independently authored non-Telegram notes only; never Telegram ingestion."""
    if origin not in ("SYNTHETIC","INDEPENDENT_OWNER_NOTE"):
        raise PermissionError("Telegram content not accepted")
    if type(as_of) is not date or not isinstance(text,str) or len(text)>256:
        raise ValueError("invalid note")
    m=CALL.fullmatch(text)
    if not m:raise ValueError("explicit format required; no inferred fields")
    instrument,strike,side,expiry,trigger,stop,targets=m.groups()
    expiry_date=date.fromisoformat(expiry)
    if expiry_date.isoformat()!=expiry or expiry_date<as_of:
        raise ValueError("invalid or past expiry")
    trigger,stop=(int(Decimal(x)*100) for x in (trigger,stop))
    target=tuple(int(Decimal(x)*100) for x in targets.split("/"))
    if not 0<stop<trigger<target[0] or any(a>=b for a,b in zip(target,target[1:])):
        raise ValueError("inconsistent levels")
    return Call(instrument,int(strike),side,expiry,trigger,stop,target,origin)

def bot_probe(token,*,connection_factory=HTTPSConnection):
    """Fixed HTTPS getMe only. No proxies, redirects, logs, raw response or retained token."""
    if not isinstance(token,str) or not TOKEN.fullmatch(token):
        return "INVALID_TOKEN_FORMAT"
    conn=None
    try:
        # Disable TLS session key logging for this connection even if set by environment.
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        conn=connection_factory(HOST,443,timeout=8,context=context)
        conn.set_debuglevel(0)
        conn.request("POST","/bot"+token+"/getMe",body=b"{}",headers={"Content-Type":"application/json","Connection":"close"})
        response=conn.getresponse()
        if response.status in (401,403):return "AUTH_REJECTED"
        if response.status==429:return "RATE_LIMITED"
        if response.status!=200:return "HTTP_BLOCKED"
        body=response.read(MAX_BODY+1)
        if len(body)>MAX_BODY:return "INVALID_RESPONSE"
        data=json.loads(body)
        if not isinstance(data,dict) or data.get("ok") is not True:return "INVALID_RESPONSE"
        result=data.get("result")
        if not isinstance(result,dict) or result.get("is_bot") is not True or type(result.get("id")) is not int or result["id"]<=0:
            return "INVALID_RESPONSE"
        return "PASS"
    except Exception:
        # Never print exceptions, URL, response content, token or bot identifiers.
        return "TRANSPORT_OR_RESPONSE_BLOCKED"
    finally:
        if conn is not None:
            try:conn.close()
            except Exception:pass

def demo():
    v=parse_independent_example("NIFTY 25000 CE EXP 2027-01-07 ABOVE 47 SL 42 TARGETS 52/55/60/70",
                                origin="SYNTHETIC",as_of=date(2026,12,31))
    return dict(stage="TG01",example=asdict(v),synthetic_only=True,
                market_contract_verified=False,profitability_verified=False,
                channel_ingestion=False,bot_network_used=False,broker_orders=0)

def main():
    import resource
    os.umask(0o077);resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    args=sys.argv[1:]
    if args==["--telegram-plan"]:out=plan()
    elif args==["--telegram-demo"]:out=demo()
    elif args==["--telegram-bot-check"]:
        # Never take secrets from command line, env, redirects, config or chat.
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            print("TITAN TG01 BOT BLOCKED | interactive terminal required");return 1
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error",getpass.GetPassWarning)
                token=getpass.getpass("BotFather token (hidden; not saved): ")
            status=bot_probe(token)
            del token
        except (Exception,KeyboardInterrupt):
            status="INPUT_BLOCKED"
        out=dict(stage="TG01",bot_auth=status,bot_authenticated=status=="PASS",
                 channel_history_access=False,channel_ingestion=False,
                 messages_sent=0,alert_delivery_verified=False,broker_orders=0)
        print("TITAN TELEGRAM TG01",json.dumps(out,sort_keys=True));return 0 if status=="PASS" else 1
    else:return 1
    print("TITAN TELEGRAM TG01",json.dumps(out,sort_keys=True,allow_nan=False));return 0
