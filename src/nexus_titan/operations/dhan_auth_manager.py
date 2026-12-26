"""Owner-operated credential lifecycle for paper-only market access.

No PIN/TOTP storage, no automatic order or worker start, no remote callback.
"""
from datetime import datetime, timedelta, time
import getpass
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import stat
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


def call(route, *, headers, params=None):
    host,method,path=ROUTES[route]
    # Fixed provider host and path; HTTPSConnection does not follow redirects.
    conn=HTTPSConnection(host,timeout=10)
    try:
        if params:
            path+="?"+urlencode(params)
        conn.request(method,path,headers=headers)
        response=conn.getresponse()
        check(response.status==200)
        raw=response.read(LIMIT+1)
        check(0<len(raw)<=LIMIT)
        data=json.loads(raw,object_pairs_hook=feed._pairs)
        check(type(data) is dict)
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


def response_token(client,data,clock=now):
    check(str(data["dhanClientId"])==client)
    token=data["accessToken"]
    credentials(client,token)
    # Profile independently confirms account, active plan and actual coverage.
    checked,until,coverage=profile(client,token,clock)
    if "expiryTime" in data:
        claimed=datetime.fromisoformat(data["expiryTime"])
        if claimed.tzinfo is None:
            claimed=claimed.replace(tzinfo=feed.IST)
        check(abs((claimed-until).total_seconds())<120)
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
    checked,until,coverage=profile(client,token,clock)
    store.activate(client,token,"WEB")
    return result("WEB",checked,until,coverage)


def oauth(store,client,key,secret,browser_action,*,clock=now):
    check(type(client) is str and re.fullmatch(r"[0-9]{1,24}",client))
    headers={"app_id":opaque(key,512),"app_secret":opaque(secret,512)}
    data=call("consent",headers=headers,params={"client_id":client})
    check(data.get("status")=="success")
    consent=opaque(data["consentAppId"],512)
    begin=feed._aware(clock())
    redirect=browser_action("https://auth.dhan.co/login/consentApp-login?"+urlencode({"consentAppId":consent}))
    tokenid=callback_id(redirect)
    check(timedelta(0)<=feed._aware(clock())-begin<=timedelta(minutes=10))
    # Consuming a new token may invalidate the previous one. Persist fail-closed first.
    store.block()
    response=call("consume",headers=headers,params={"tokenId":tokenid})
    token,checked,until,coverage=response_token(client,response,clock)
    store.activate(client,token,"OAUTH")
    return result("OAUTH",checked,until,coverage)


def renew(store,*,clock=now,authorized=False):
    check(authorized is True)
    old=store.read()
    check(old["state"]=="ACTIVE" and old["origin"]=="WEB")
    client,token=old["client"],old["token"]
    checked,until,_=profile(client,token,clock)
    check(timedelta(0)<until-checked<=timedelta(hours=24,minutes=2))
    store.block()
    data=call("renew",headers={"access-token":token,"dhanClientId":client})
    fresh,checked2,until2,coverage=response_token(client,data,clock)
    check(fresh!=token and checked2>=checked and until2>until)
    store.activate(client,fresh,"WEB")
    # Rejection evidence optional; failure cannot invalidate a verified replacement.
    try:
        old_rejected=denial(client,token)
    except Exception:
        old_rejected=None
    return result("WEB",checked2,until2,coverage,old_rejected_http=old_rejected)


def health(store,clock=now):
    data=store.read()
    if data["state"]!="ACTIVE":
        return dict(state=data["state"],broker_orders=0,paper_only=True)
    checked,until,coverage=profile(data["client"],data["token"],clock)
    return result(data["origin"],checked,until,coverage)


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
        return 0 if out["state"]=="PROFILE_ACTIVE" else 1
    except (Exception,KeyboardInterrupt):
        print("AUTH UNVERIFIED | no auto retry or broker orders | check health or reauthenticate")
        return 1
