"""Read-only paper session preflight. No renewal, rearm, orders or state writes."""
from datetime import datetime, time, timedelta
from pathlib import Path
import fcntl
import json
import sys
from time import sleep
from nexus_titan.operations import dhan_auth_manager as auth, dhan_session_watch as w, dhan_readiness as readiness, dhan_pulse as pulse

TRANSIENT = {'TRANSPORT', 'TIMEOUT'}


def health_retry(store, clock=auth.now, pause=sleep):
    """One bounded repeat of a read-only profile check; never repeat mutation."""
    try:
        return auth.health(store, clock), 1
    except auth.Diagnostic as exc:
        if exc.stage != 'PROFILE_HEALTH' or exc.reason not in TRANSIENT:
            raise
    pause(2)
    return auth.health(store, clock), 2


def coverage(health, day):
    end = datetime.combine(day, time(15, 30), auth.feed.IST)
    if health['state'] != 'PROFILE_ACTIVE':
        return False
    checked = auth.feed._aware(datetime.fromisoformat(health['checked_at']))
    usable = auth.feed._aware(datetime.fromisoformat(health['usable_until']))
    # Do not count a profile check from a different day or assume holidays.
    return checked.date() == day and usable >= end


def prior_state(root, today):
    """Conservative eligibility assessment, intentionally no same-day retry."""
    date = today.isoformat()
    days = []
    for item in root.iterdir():
        try:
            if datetime.fromisoformat(item.name).date().isoformat() == item.name:
                days.append(item.name)
        except ValueError:
            pass
    if (root/'latest').is_symlink():
        return 'UNVERIFIED_JOURNAL'
    if not (root/'latest').exists():
        return 'FIRST_SESSION' if not days else 'ORPHAN_JOURNAL'
    previous = w.current(root)
    if previous.is_symlink() or (previous/'events.sqlite').is_symlink():
        return 'UNVERIFIED_JOURNAL'
    if previous.name >= date or (root/date).exists():
        return 'DAY_ALREADY_USED'
    if not days or max(days) != previous.name:
        return 'ORPHAN_JOURNAL'
    row = w.read(previous)
    if 'stage' not in row:
        return 'INTERRUPTED'
    if row['position'] or row['pending'] or row['halted']:
        return 'UNRESOLVED_OR_HALTED'
    if row['samples']:
        w.read(previous, audit=True)
    else:
        return 'NO_REPLAY_EVIDENCE'
    return 'PRIOR_FLAT_REPLAY_PASS'


def preflight(root, store, clock=auth.now, pause=sleep):
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        start = auth.feed._aware(clock())
        out = dict(paper_only=True, broker_orders=0, starts_worker=False,
                   automatic_renewal=False, exchange_calendar_verified=False,
                   day=start.date().isoformat(), eligible=False)
        if start.weekday() >= 5 or not time(9) <= start.time() < time(15,20):
            return dict(out, reason='OUTSIDE_START_WINDOW')
        previous = prior_state(root, start.date())
        if previous not in ('FIRST_SESSION', 'PRIOR_FLAT_REPLAY_PASS'):
            return dict(out, reason=previous)
        health, attempts = health_retry(store, clock, pause)
        finish = auth.feed._aware(clock())
        if not start <= finish or finish.date()!=start.date() or finish.time()>=time(15,20):
            return dict(out, reason='WINDOW_CHANGED', attempts=attempts)
        if health['state'] != 'PROFILE_ACTIVE':
            return dict(out, reason=health['state'], attempts=attempts)
        if not coverage(health, start.date()):
            return dict(out, reason='COVERAGE_SHORT', attempts=attempts)
        return dict(out, eligible=True, reason='PREFLIGHT_PASS', attempts=attempts,
                    checked_at=health['checked_at'], usable_until=health['usable_until'], prior=previous,
                    owner_start_required=True)


def audit(root):
    """Existing replay policy, with actual days never promoted automatically."""
    report = readiness.sessions(root)
    return dict(report, promotion=False, live_trading_authorized=False,
                distinct_day_requirement_met=report['eligible_days']>=report['required_days'])


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root = Path.cwd()/'sessions'
    try:
        args = sys.argv[1:]
        if args == ['--health']:
            out, attempts = health_retry(auth.Store(Path.home()/'titan-research'/'auth297-private'))
            out = dict(out, attempts=attempts, automatic_renewal=False)
        elif args == ['--preflight']:
            out = preflight(root, auth.Store(Path.home()/'titan-research'/'auth297-private'))
        elif args == ['--sessions']:
            out = audit(root)
        elif args == ['--interrupted']:
            out = readiness.inspect_interrupted(root)
        elif args == ['--monitor']:
            out = pulse.snapshot(root)
        else:
            raise ValueError()
        print('PAPER READINESS',json.dumps(out,sort_keys=True))
        return 1 if out.get('eligible') is False or out.get('state') in ('NOT_CONFIGURED','REAUTH_REQUIRED') else 0
    except auth.Diagnostic as exc:
        print('PAPER DIAGNOSTIC',json.dumps(exc.public(),sort_keys=True))
    except (Exception, KeyboardInterrupt):
        print('PAPER UNVERIFIED | active worker or unavailable evidence | no changes')
    return 1
