"""Owner-guided profile-only authentication evidence; credentials stay in memory."""
from datetime import datetime, timedelta
import getpass
import hmac
import re
import sys
import warnings
from nexus_titan.data import dhan_readonly as feed


def now():
    return datetime.now(feed.IST)


def credentials(client, token):
    feed.check(type(client) is str and re.fullmatch(r"[0-9]{1,24}", client)
               and type(token) is str and re.fullmatch(r"[A-Za-z0-9._~-]{1,4096}", token))


def valid(client, token, clock):
    credentials(client, token)
    profile = feed._read("profile", client, token)
    checked = feed._aware(clock())
    until = datetime.strptime(profile["tokenValidity"], "%d/%m/%Y %H:%M").replace(tzinfo=feed.IST)
    feed._expiry(profile, client, checked)
    return checked, until


def denial(client, token):
    credentials(client, token)
    try:
        feed._read("profile", client, token)
    except feed.ProfileDenied as exc:
        if exc.args in ((401,), (403,)):
            return exc.args[0]
        raise ValueError("UNVERIFIED") from None
    raise ValueError("OLD_TOKEN_NOT_REJECTED")


def prove(mode, client, old, owner_action, fresh_input, *, clock=now, authorized=False):
    feed.check(authorized is True and mode in ("EXPIRY", "REVOKE"))
    before, expiry = valid(client, old, clock)
    if mode == "EXPIRY":
        feed.check(timedelta(0) < expiry-before <= timedelta(minutes=5))
    owner_action(mode, expiry)
    after = feed._aware(clock())
    feed.check(before <= after)
    if mode == "EXPIRY":
        feed.check(expiry <= after <= expiry+timedelta(minutes=5))
    else:
        feed.check(after < expiry and after-before <= timedelta(minutes=10))
    code = denial(client, old)
    # A revoke test is only meaningful before natural expiry.
    rejected_at = feed._aware(clock())
    feed.check(rejected_at >= after)
    if mode == "REVOKE":
        feed.check(rejected_at < expiry)
    fresh = fresh_input()
    credentials(client, fresh)
    feed.check(not hmac.compare_digest(old, fresh))
    checked, _ = valid(client, fresh, clock)
    feed.check(checked >= rejected_at)
    return dict(mode=mode, old_valid=True, old_rejected_http=code, fresh_distinct=True,
                fresh_account_match=True, start=before.isoformat(), old_expiry=expiry.isoformat(),
                rejected_at=rejected_at.isoformat(), checked_at=checked.isoformat(),
                owner_attested_revoke=mode=="REVOKE", broker_orders=0,
                research_only=True, provider_revocation_cause_independently_verified=False)


def main():
    import json
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        feed.check(len(sys.argv)==1 and sys.stdin.isatty() and sys.stdout.isatty())
        print("Profile-only. Stop all jobs using this token first. No token stored or revoked by TITAN.")
        mode = input("Type EXPIRY (within 5 min of expiry) or REVOKE (manual owner action) > ")
        feed.check(mode in ("EXPIRY","REVOKE"))
        with warnings.catch_warnings():
            warnings.simplefilter("error",getpass.GetPassWarning)
            client=getpass.getpass("Dhan client ID (hidden) > ")
            old=getpass.getpass("Current active token (hidden) > ")
            def action(mode, expiry):
                print("Old token verified active. Expiry IST:", expiry.isoformat())
                if mode=="REVOKE":
                    feed.check(input("Manually invalidate this token only if safe; type REVOKED after action > ")=="REVOKED")
                else:
                    feed.check(input("Wait until expiry, then type EXPIRED > ")=="EXPIRED")
            result=prove(mode,client,old,action,lambda:getpass.getpass("New token, same account (hidden) > "),authorized=True)
        print("LIFECYCLE EVIDENCE",json.dumps(result,sort_keys=True))
        print("Review requires both EXPIRY and REVOKE evidence; no automatic readiness promotion.")
        return 0
    except (Exception,KeyboardInterrupt):
        print("LIFECYCLE UNVERIFIED | no broker orders | no automatic retry")
        return 1
