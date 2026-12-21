"""Interactive, one-shot profile inspection. No token storage or renewal."""
from datetime import datetime
import getpass
import re
import sys
import warnings

from nexus_titan.data import dhan_readonly as feed


def inspect_session(client, token, *, authorized=False, clock=lambda: datetime.now(feed.IST)):
    """Return only fixed status codes. Active means profile metadata, not feed verification."""
    if authorized is not True:
        return "APPROVAL_REQUIRED"
    if not (type(client) is str and re.fullmatch(r"[0-9]{1,24}", client)
            and type(token) is str and re.fullmatch(r"[A-Za-z0-9._~-]{1,4096}", token)):
        return "INVALID_INPUT"
    try:
        profile = feed._read("profile", client, token)
    except Exception:
        return "PROFILE_REQUEST_FAILED"
    try:
        if str(profile["dhanClientId"]) != client:
            return "ACCOUNT_MISMATCH"
        now = feed._aware(clock())
        until = datetime.strptime(profile["tokenValidity"], "%d/%m/%Y %H:%M").replace(tzinfo=feed.IST)
        if now >= until:
            return "TOKEN_EXPIRED"
        if profile["dataPlan"] == "Inactive":
            return "ACCOUNT_MATCH_DATA_INACTIVE"
        if profile["dataPlan"] != "Active":
            return "ACCOUNT_MATCH_DATA_UNKNOWN"
        if feed._expiry(profile, client, now) > now:
            return "ACCOUNT_MATCH_DATA_ACTIVE"
    except Exception:
        pass
    return "PROFILE_VALIDITY_UNCONFIRMED"


def main():
    if len(sys.argv) != 1 or not sys.stdin.isatty() or not sys.stdout.isatty():
        return 2
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            if input("Only GET /v2/profile. Type CHECK to proceed > ") != "CHECK":
                return 2
            client = getpass.getpass("Dhan client ID (hidden) > ")
            token = getpass.getpass("Dhan access token (hidden) > ")
            result = inspect_session(client, token, authorized=True)
            del client, token
    except (Exception, KeyboardInterrupt):
        print("CANCELLED")
        return 2
    print("TITAN PROFILE", result, "| feed unverified | 0 orders")
    return 0 if result == "ACCOUNT_MATCH_DATA_ACTIVE" else 1


if __name__ == "__main__":
    sys.exit(main())
