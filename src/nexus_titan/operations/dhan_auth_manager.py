"""Owner-operated credential lifecycle for paper-only market access.

No PIN/TOTP storage, no automatic order or worker start, no remote callback.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, time
import getpass
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import stat
import ssl
import sys
from urllib.parse import urlencode, urlsplit, parse_qs
import uuid
import warnings

from nexus_titan.data import dhan_readonly as feed
from nexus_titan.operations import dhan_session_watch as w
from nexus_titan.operations.dhan_auth_lifecycle import credentials, denial

CALLBACK = "http://127.0.0.1:8765/titan-dhan-callback"
LIMIT = 65536
ROUTES = {
    "consent": ("auth.dhan.co", "POST", "/app/generate-consent"),
    "consume": ("auth.dhan.co", "GET", "/app/consumeApp-consent"),
    "renew": ("api.dhan.co", "GET", "/v2/RenewToken"),
}


def now():
    return datetime.now(feed.IST)


def check(ok):
    if not ok:
        raise ValueError("AUTH_MANAGER_UNVERIFIED")


def opaque(value, maxlen=4096):
    check(type(value) is str and 0 < len(value) <= maxlen and re.fullmatch(r"[!-~]+", value))
    return value


def callback_id(url):
    p = urlsplit(opaque(url,8192))
    c = urlsplit(CALLBACK)
    check((p.scheme,p.netloc,p.path)==(c.scheme,c.netloc,c.path) and not p.fragment)
    q = parse_qs(p.query,strict_parsing=True,keep_blank_values=True,max_num_fields=1)
    check(set(q)=={"tokenId"} and len(q["tokenId"])==1)
    return opaque(q["tokenId"][0],512)


STAGES={"INPUT","STORE_READ","STORE_BLOCK","STORE_COMMIT","PROFILE_BEFORE","PROFILE_AFTER",
        "PROFILE_HEALTH","CONSENT","CALLBACK","CONSUME","RENEW_HTTP","RENEW_SCHEMA",
        "TOKEN_SCHEMA","RENEW_RESULT","START_PREFLIGHT","PLAN"}
REASONS={"HTTP_STATUS","RESPONSE_SIZE","JSON_SCHEMA","TRANSPORT","TLS","TIMEOUT","VALIDATION",
         "MISSING_TOKEN","CONFLICTING_TOKEN_FIELDS","ACCOUNT_MISMATCH","EXPIRY_MISMATCH",
         "EXPIRED_OR_COVERAGE_SHORT","REAUTH_REQUIRED","STORE_PERMISSIONS","CANCELLED"}
FIELDS=("accessToken","token","dhanClientId","expiryTime","createTime")


class Diagnostic(ValueError):
    def __init__(self,stage,reason,*,http=None,fields=None):
        super().__init__("AUTH_UNVERIFIED")
        self.stage=stage if stage in STAGES else "INPUT"
        self.reason=reason if reason in REASONS else "VALIDATION"
        self.http=http if type(http) is int and 100<=http<=599 else None
        self.fields={k:bool(fields.get(k)) for k in FIELDS} if type(fields) is dict else None

    def public(self):
        out=dict(stage=self.stage,reason=self.reason)
        if self.http is not None:out["http"]=self.http
        if self.fields is not None:out["known_fields_present"]=self.fields
        return out


@contextmanager
def stage(name):
    try:
        yield
    except Diagnostic:
        raise
    except feed.ProfileDenied as exc:
        raise Diagnostic(name,"HTTP_STATUS",http=exc.args[0] if exc.args else None) from None
    except TimeoutError:
        raise Diagnostic(name,"TIMEOUT") from None
    except ssl.SSLError:
        raise Diagnostic(name,"TLS") from None
    except OSError:
        raise Diagnostic(name,"TRANSPORT") from None
    except Exception:
        raise Diagnostic(name,"VALIDATION") from None


def call(route, *, headers, params=None):
    host,method,path=ROUTES[route]
    name={"consent":"CONSENT","consume":"CONSUME","renew":"RENEW_HTTP"}[route]
    with stage(name):
        conn=HTTPSConnection(host,timeout=10)
        try:
            if params:
                path+="?"+urlencode(params)
            conn.request(method,path,headers=headers)
            response=conn.getresponse()
            if response.status!=200:
                raise Diagnostic(name,"HTTP_STATUS",http=response.status)
            raw=response.read(LIMIT+1)
            if not 0<len(raw)<=LIMIT:
                raise Diagnostic(name,"RESPONSE_SIZE",http=200)
            try:
                data=json.loads(raw,object_pairs_hook=feed._pairs)
            except Exception:
                raise Diagnostic(name,"JSON_SCHEMA",http=200) from None
            if type(data) is not dict:
                raise Diagnostic(name,"JSON_SCHEMA",http=200)
            return data
        finally:
            conn.close()


def profile(client,token,clock=now):
    credentials(client,token)
    data=feed._read("profile",client,token)
    checked=feed._aware(clock())
    token_until=datetime.strptime(data["tokenValidity"],"%d/%m/%Y %H:%M").replace(tzinfo=feed.IST)
    coverage=feed._expiry(data,client,checked)
    check(checked<coverage<=token_until<=checked+timedelta(hours=24,minutes=2))
    return checked, token_until, coverage


def response_token(client,data,clock=now,*,renewal=False):
    name="RENEW_SCHEMA" if renewal else "TOKEN_SCHEMA"
    fields={k:k in data for k in FIELDS} if type(data) is dict else {}
    with stage(name):
        check(type(data) is dict)
        if ("dhanClientId" in data and str(data["dhanClientId"])!=client) or (not renewal and "dhanClientId" not in data):
            raise Diagnostic(name,"ACCOUNT_MISMATCH",fields=fields)
        candidates=[data[k] for k in ("accessToken","token") if k in data and (renewal or k=="accessToken")]
        if not candidates:
            raise Diagnostic(name,"MISSING_TOKEN",fields=fields)
        if any(type(x) is not str or x!=candidates[0] for x in candidates):
            raise Diagnostic(name,"CONFLICTING_TOKEN_FIELDS",fields=fields)
        token=candidates[0]
        credentials(client,token)
    # The renewal envelope may omit client ID. Profile must always verify it.
    with stage("PROFILE_AFTER"):
        checked,until,coverage=profile(client,token,clock)
    if "expiryTime" in data:
        with stage(name):
            claimed=datetime.fromisoformat(data["expiryTime"])
            if claimed.tzinfo is None:
                claimed=claimed.replace(tzinfo=feed.IST)
            if abs((claimed-until).total_seconds())>=120:
                raise Diagnostic(name,"EXPIRY_MISMATCH",fields=fields)
    return token,checked,until,coverage


class Store:
    """Token file only, POSIX owner-only, atomic replacement, no backups."""
    def __init__(self, root):
        self.root=Path(root)

    def directory(self):
        self.root.mkdir(mode=0o700,exist_ok=True)
        fd=os.open(self.root,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY)
        info=os.fstat(fd)
        if info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700:
            os.close(fd)
            raise ValueError("AUTH_STORE_PERMISSIONS")
        return fd

    def read(self):
        fd=self.directory()
        try:
            try:
                f=os.open("token.json",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
            except FileNotFoundError:
                return {"state":"NOT_CONFIGURED"}
            with os.fdopen(f,"rb") as file:
                info=os.fstat(file.fileno())
                check(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and stat.S_IMODE(info.st_mode)==0o600
                      and info.st_nlink==1 and 0<info.st_size<=LIMIT)
                data=json.loads(file.read(LIMIT+1),object_pairs_hook=feed._pairs)
            check(type(data) is dict)
            if data=={"state":"REAUTH_REQUIRED"}:
                return data
            check(set(data)=={"state","client","token","origin"} and data["state"]=="ACTIVE"
                  and data["origin"] in ("WEB","OAUTH"))
            credentials(data["client"],data["token"])
            return data
        finally:
            os.close(fd)

    def write(self,data):
        # Validate existing target before replacement; never follow links.
        self.read()
        fd=self.directory()
        name=".token-"+uuid.uuid4().hex
        try:
            f=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
            with os.fdopen(f,"w") as file:
                json.dump(data,file,separators=(",",":"))
                file.flush()
                os.fsync(file.fileno())
            os.replace(name,"token.json",src_dir_fd=fd,dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            try:os.unlink(name,dir_fd=fd)
            except FileNotFoundError:pass
            os.close(fd)

    def block(self):
        self.write({"state":"REAUTH_REQUIRED"})

    def activate(self,client,token,origin):
        credentials(client,token)
        check(origin in ("WEB","OAUTH"))
        self.write(dict(state="ACTIVE",client=client,token=token,origin=origin))


def result(origin,checked,until,coverage,**extra):
    return dict(state="PROFILE_ACTIVE",origin=origin,checked_at=checked.isoformat(),
                token_expiry=until.isoformat(),usable_until=coverage.isoformat(),
                paper_only=True,broker_orders=0,**extra)


def import_web(store,client,token,*,clock=now):
    with stage("PROFILE_BEFORE"):
        checked,until,coverage=profile(client,token,clock)
    with stage("STORE_COMMIT"):
        store.activate(client,token,"WEB")
    return result("WEB",checked,until,coverage)


def oauth(store,client,key,secret,browser_action,*,clock=now):
    check(type(client) is str and re.fullmatch(r"[0-9]{1,24}",client))
    headers={"app_id":opaque(key,512),"app_secret":opaque(secret,512)}
    with stage("CONSENT"):
        data=call("consent",headers=headers,params={"client_id":client})
        check(data.get("status")=="success")
        consent=opaque(data["consentAppId"],512)
    begin=feed._aware(clock())
    redirect=browser_action("https://auth.dhan.co/login/consentApp-login?"+urlencode({"consentAppId":consent}))
    with stage("CALLBACK"):
        tokenid=callback_id(redirect)
        check(timedelta(0)<=feed._aware(clock())-begin<=timedelta(minutes=10))
    # Consuming a new token may invalidate the previous one. Persist fail-closed first.
    with stage("STORE_BLOCK"):
        store.block()
    with stage("CONSUME"):
        response=call("consume",headers=headers,params={"tokenId":tokenid})
    token,checked,until,coverage=response_token(client,response,clock)
    with stage("STORE_COMMIT"):
        store.activate(client,token,"OAUTH")
    return result("OAUTH",checked,until,coverage)


def renew(store,*,clock=now,authorized=False):
    with stage("INPUT"):
        check(authorized is True)
    with stage("STORE_READ"):
        old=store.read()
        if old["state"]!="ACTIVE":
            raise Diagnostic("STORE_READ","REAUTH_REQUIRED")
        check(old["origin"]=="WEB")
    client,token=old["client"],old["token"]
    with stage("PROFILE_BEFORE"):
        checked,until,_=profile(client,token,clock)
        check(timedelta(0)<until-checked<=timedelta(hours=24,minutes=2))
    with stage("STORE_BLOCK"):
        store.block()
    with stage("RENEW_HTTP"):
        data=call("renew",headers={"access-token":token,"dhanClientId":client})
    fresh,checked2,until2,coverage=response_token(client,data,clock,renewal=True)
    with stage("RENEW_RESULT"):
        check(checked2>=checked)
    changed=fresh!=token
    extended=until2>until
    # Preserve a profile-verified replacement even if renewal extension is not proven.
    with stage("STORE_COMMIT"):
        store.activate(client,fresh,"WEB")
    old_rejected=None
    if changed:
        try:
            old_rejected=denial(client,token)
        except Exception:
            pass
    return result("WEB",checked2,until2,coverage,old_rejected_http=old_rejected,
                  token_changed=changed,expiry_extended=extended,
                  renewal_verified=changed and extended)


def health(store,clock=now):
    with stage("STORE_READ"):
        data=store.read()
    if data["state"]!="ACTIVE":
        return dict(state=data["state"],broker_orders=0,paper_only=True)
    with stage("PROFILE_HEALTH"):
        checked,until,coverage=profile(data["client"],data["token"],clock)
    return result(data["origin"],checked,until,coverage)


def plan(store,clock=now):
    out=health(store,clock)
    out.update(schedule_enabled=False,automatic_renewal=False,broker_orders=0)
    if out["state"]!="PROFILE_ACTIVE":
        out["plan"]="REAUTH_REQUIRED"
        return out
    checked=datetime.fromisoformat(out["checked_at"])
    until=datetime.fromisoformat(out["token_expiry"])
    usable=datetime.fromisoformat(out["usable_until"])
    due=until-timedelta(hours=6)
    # Advisory only; never runs a job or assumes exchange holiday calendar.
    inside=checked.weekday()<5 and time(8,45)<=checked.time()<time(15,35)
    out.update(renew_after=due.isoformat(),remaining_minutes=int((until-checked).total_seconds()//60),
               plan=("OAUTH_OWNER_LOGIN" if out["origin"]!="WEB" else
                     "DATA_PLAN_COVERAGE_SHORT" if usable<until else
                     "WAIT_OUTSIDE_MARKET_WINDOW" if inside else "NOT_DUE" if checked<due else
                     "OWNER_RENEWAL_ELIGIBLE"))
    return out


def probe_web(client,token,clock=now):
    # Read only. Does not import, rotate or record credentials.
    with stage("PROFILE_HEALTH"):
        checked,until,coverage=profile(client,token,clock)
    return result("WEB",checked,until,coverage,stored=False)


def managed_credentials(store,start,clock=now):
    data=store.read()
    check(data["state"]=="ACTIVE")
    checked,_,coverage=profile(data["client"],data["token"],clock)
    check(checked.date()==start.date() and coverage>=datetime.combine(start.date(),time(15,30),feed.IST))
    return data["client"],data["token"]


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    os.umask(0o077)
    store=Store(Path.home()/"titan-research"/"auth297-private")
    try:
        args=sys.argv[1:]
        if args==["--health"]:
            out=health(store)
        elif args==["--plan"]:
            out=plan(store)
        elif args==["--start"]:
            w.launch(Path.cwd()/"sessions",credential_loader=lambda start:managed_credentials(store,start))
            return 0
        else:
            check(sys.stdin.isatty() and sys.stdout.isatty() and len(args)==1)
            with warnings.catch_warnings():
                warnings.simplefilter("error",getpass.GetPassWarning)
                if args==["--import-web"]:
                    check(input("Import WEB-generated token into owner-only VPS file. Type IMPORT > ")=="IMPORT")
                    out=import_web(store,getpass.getpass("Client ID (hidden) > "),getpass.getpass("Web access token (hidden) > "))
                elif args==["--probe-web"]:
                    check(input("Read-only profile check, no storage. Type PROBE > ")=="PROBE")
                    out=probe_web(getpass.getpass("Client ID (hidden) > "),getpass.getpass("Web access token (hidden) > "))
                elif args==["--renew"]:
                    check(input("Renew may invalidate old token in other apps. Type RENEW > ")=="RENEW")
                    out=renew(store,authorized=True)
                elif args==["--oauth"]:
                    print("Candidate redirect:",CALLBACK)
                    check(input("Confirm registered loopback redirect and no other token users. Type OAUTH > ")=="OAUTH")
                    def action(url):
                        print("Open this temporary Dhan login URL on your phone; do not screenshot it:",url)
                        return getpass.getpass("Paste complete loopback redirect URL (hidden) > ")
                    out=oauth(store,getpass.getpass("Client ID (hidden) > "),getpass.getpass("API Key (hidden) > "),
                              getpass.getpass("API Secret (hidden) > "),action)
                else:
                    raise ValueError()
        print("AUTH HEALTH",json.dumps(out,sort_keys=True))
        return 0 if out["state"]=="PROFILE_ACTIVE" and out.get("renewal_verified",True) else 1
    except Diagnostic as exc:
        print("AUTH DIAGNOSTIC",json.dumps(exc.public(),sort_keys=True))
        print("AUTH UNVERIFIED | no auto retry or broker orders | check health or reauthenticate")
        return 1
    except (Exception,KeyboardInterrupt):
        print("AUTH DIAGNOSTIC",json.dumps({"stage":"INPUT","reason":"CANCELLED_OR_VALIDATION"}))
        print("AUTH UNVERIFIED | no auto retry or broker orders | check health or reauthenticate")
        return 1
