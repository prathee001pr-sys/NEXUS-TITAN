"""Stage 318: explicit owner partial-day paper launch; no full-day credit."""
from datetime import datetime, time
import fcntl
import json
import os
from pathlib import Path
import sys
from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_acceptance as a, dhan_auth_manager as auth
from nexus_titan.operations import dhan_session_watch as w


def partial_window(t):
    t=auth.feed._aware(t)
    # Deliberately miss the entire first minute. Existing exact 375-minute
    # acceptance cannot count this mode as a full session.
    return t.weekday()<5 and time(9,16)<=t.time()<time(15)


def credentials(root,store,start,clock=w.now):
    current=auth.feed._aware(clock())
    check(partial_window(start) and partial_window(current)
          and start<=current and start.date()==current.date())
    check(a.pre.prior_state(root,start.date()) in ('FIRST_SESSION','PRIOR_FLAT_REPLAY_PASS'))
    data=store.read()
    check(data['state']=='ACTIVE')
    with auth.stage('PROFILE_HEALTH'):
        checked,_,usable=auth.profile(data['client'],data['token'],clock)
    final=auth.feed._aware(clock())
    end=datetime.combine(start.date(),time(15,30),auth.feed.IST)
    check(current<=checked<=final and final.date()==start.date()
          and partial_window(final) and usable>end)
    return data['client'],data['token']


def preflight(root,store,clock=w.now):
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        start=auth.feed._aware(clock())
        out=dict(day=start.date().isoformat(),paper_only=True,broker_orders=0,
                 full_day_credit=False,starts_worker=False,automatic_renewal=False,
                 exchange_calendar_verified=False,eligible=False)
        if not partial_window(start):
            return dict(out,reason='OUTSIDE_PARTIAL_WINDOW')
        prior=a.pre.prior_state(root,start.date())
        if prior not in ('FIRST_SESSION','PRIOR_FLAT_REPLAY_PASS'):
            return dict(out,reason=prior)
        credentials(root,store,start,clock)
        return dict(out,eligible=True,reason='PARTIAL_PREFLIGHT_PASS',owner_start_required=True)


def launch(root,store):
    check(sys.stdin.isatty() and sys.stdout.isatty() and partial_window(w.now()))
    print('PARTIAL PAPER ONLY | not eligible for full-day acceptance | no broker orders')
    check(input('Type PARTIAL > ')=='PARTIAL')
    w.launch(root,credential_loader=lambda start:credentials(root,store,start,clock=w.now))


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    os.umask(0o077)
    root=Path.cwd()/'sessions'
    vault=Path.home()/'titan-research'/'auth297-private'
    try:
        check(vault.is_dir() and not vault.is_symlink())
        store=auth.Store(vault)
        if sys.argv[1:]==['--preflight']:
            out=preflight(root,store)
            print('PARTIAL PREFLIGHT',json.dumps(out,sort_keys=True))
            return 0 if out['eligible'] else 1
        if sys.argv[1:]==['--start']:
            launch(root,store)
            return 0
        raise ValueError()
    except auth.Diagnostic as exc:
        print('PARTIAL DIAGNOSTIC',json.dumps(exc.public(),sort_keys=True))
    except (Exception,KeyboardInterrupt):
        print('PARTIAL BLOCKED | no automatic restart, renewal or broker orders')
    return 1
