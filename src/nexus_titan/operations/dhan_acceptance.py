"""Owner-started full-day paper run and read-only acceptance evidence.

Never renew credentials, rearm interrupted sessions, change risk or send orders.
"""
from contextlib import closing
from datetime import datetime, time, timedelta
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
from time import sleep
from nexus_titan.operations import dhan_preflight as pre
from nexus_titan.operations import dhan_auth_manager as auth, dhan_session_watch as w, dhan_pulse as pulse
from nexus_titan.data.dhan_readonly import check


def full_day_window(t):
    t = auth.feed._aware(t)
    return t.weekday() < 5 and time(9) <= t.time() < time(9,15)


def launch_credentials(root, store, start, clock=auth.now, pause=sleep):
    """Called by launch under its exclusive owner lock, after explicit SIM consent."""
    current = auth.feed._aware(clock())
    check(full_day_window(start) and full_day_window(current) and start <= current and current.date()==start.date())
    check(pre.prior_state(root,start.date()) in ('FIRST_SESSION','PRIOR_FLAT_REPLAY_PASS'))
    data = store.read()
    check(data['state']=='ACTIVE')
    token, client = data['token'], data['client']
    def verify():
        with auth.stage('PROFILE_HEALTH'):
            return auth.profile(client,token,clock)
    try:
        checked, _, usable = verify()
    except auth.Diagnostic as exc:
        if exc.reason not in pre.TRANSIENT or exc.stage!='PROFILE_HEALTH':
            raise
        pause(2)
        if not full_day_window(clock()):
            raise ValueError('WINDOW_CHANGED') from None
        checked, _, usable = verify()
    end = datetime.combine(start.date(),time(15,30),auth.feed.IST)
    final = auth.feed._aware(clock())
    # Same strict coverage rule as the existing worker, not merely equality.
    check(current <= checked <= final and final.date()==start.date() and full_day_window(final) and usable>end)
    return client,token


def launch(root,store):
    check(full_day_window(w.now()))
    w.launch(root,credential_loader=lambda start:launch_credentials(root,store,start,clock=w.now))


def monitor_receipt(root,clock=w.now):
    """Match the actual v278 PWA data contract; do not assert phone delivery."""
    x = pulse.snapshot(root,clock)
    check(x['v']==278 and x['paper'] is True and x['orders']==0)
    check(x['closed']<=5 and x['closed']*2<=x['samples'])
    check(x['state'] not in ('STOPPED','BLOCKED','HALTED') or (not x['leg'] and not x['pending']))
    check(x['state']!='UNRESOLVED' or bool(x['leg']))
    checked = datetime.fromtimestamp(x['at']/1000,auth.feed.IST)
    sample = datetime.fromtimestamp(x['sample']/1000,auth.feed.IST) if x['sample'] is not None else None
    receipt = dict(check_ist=checked.isoformat(timespec='seconds'),sample_ist=sample.isoformat(timespec='seconds') if sample else None,
                   samples=x['samples'],state=x['state'],cause=x['cause'],gap=x.get('gap',''),leg=x['leg'],units=x['units'],
                   pending=x['pending'],cash_paise=x['cash'],net_paise=x['net'],fees_paise=x['fees'],closed=x['closed'],
                   scores=x['scores'],broker_orders=0,paper_only=True)
    if x['leg'] and x['state']!='FRESH':
        receipt['net_paise']=None
    return dict(receipt=receipt, sample_epoch_ms=x['sample'], check_epoch_ms=x['at'],
                active_position=bool(x['leg']),android_delivery_verified=False,owner_comparison_required=True)


def session_record(folder):
    check(not folder.is_symlink() and not (folder/'events.sqlite').is_symlink())
    report=w.read(folder,audit=True)
    digest=sha256()
    expected_day=datetime.fromisoformat(folder.name).date()
    expected={datetime.combine(expected_day,time(9,15),auth.feed.IST)+timedelta(minutes=i) for i in range(375)}
    minutes=set(); first=last=None; gaps=max_gap=quotes=0; paused=0; reset=False
    with closing(sqlite3.connect((folder/'events.sqlite').as_uri()+'?mode=ro',uri=True)) as conn:
        for seq,kind,snap,raw in conn.execute('SELECT seq,kind,snapshot,report FROM events ORDER BY seq'):
            # Hash content in event order, not file metadata or a provider secret.
            digest.update((w.encode([seq,kind,snap,raw])+'\n').encode())
            if kind=='START':
                row=json.loads(raw)
                reset=(row['cash']==row['equity']==w.m.INITIAL and row['fees']==row['closed']==row['samples']==0
                       and row['net']==0 and not row['position'] and not row['pending'])
            elif kind=='PAUSE':
                paused+=1
            elif kind=='QUOTE':
                stamp=auth.feed._aware(datetime.fromisoformat(json.loads(snap)['received']))
                check(stamp.date()==expected_day and (last is None or stamp>last))
                if last is not None:
                    gap=(stamp-last)//timedelta(milliseconds=1)
                    gaps+=int(gap>5000 or stamp-last>timedelta(seconds=5)); max_gap=max(max_gap,gap)
                first=first or stamp;last=stamp;quotes+=1
                minutes.add(stamp.replace(second=0,microsecond=0))
    check(first is not None and last is not None and quotes==report['samples'] and reset)
    clean=report['action']=='STOPPED' and report['stage']=='SESSION_END' and not report['position'] and not report['pending'] and not report['halted']
    check(report['simulation_only'] is True and report['broker_orders_transmitted']==0 and report['live_trading_authorized'] is False)
    complete=minutes==expected
    return dict(day=folder.name,replay='PASS',daily_reset=True,first=first.isoformat(),last=last.isoformat(),
                samples=quotes,minutes_observed=len(minutes&expected),missing_minutes=len(expected-minutes),
                outside_minutes=len(minutes-expected),intervals_over_5s=gaps,max_gap_ms=max_gap,pause_events=paused,
                closed=report['closed'],net_paise=report['net'],fees_paise=report['fees'],normal_end=clean,
                eligible_full_session=bool(complete and clean),event_sha256=digest.hexdigest(),broker_orders=0)


def sessions(root):
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        rows=[]
        for folder in sorted(root.iterdir()):
            try:
                if datetime.fromisoformat(folder.name).date().isoformat()!=folder.name:continue
            except ValueError:continue
            try:
                check(folder.is_dir() and not folder.is_symlink())
                rows.append(session_record(folder))
            except Exception:
                rows.append(dict(day=folder.name,replay='UNVERIFIED',eligible_full_session=False))
        eligible=sum(x['eligible_full_session'] for x in rows)
        return dict(sessions=rows,eligible_days=eligible,required_days=3,days_threshold_met=eligible>=3,
                    owner_verification_required=True,continuous_feed_proven=False,promotion=False,broker_orders=0)


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE,(0,0));os.umask(0o077)
    root=Path.cwd()/'sessions'
    try:
        args=sys.argv[1:]
        if args==['--start']:
            launch(root,auth.Store(Path.home()/'titan-research'/'auth297-private'));return 0
        if args==['--monitor']:
            out=monitor_receipt(root)
        elif args==['--sessions']:
            out=sessions(root)
        else:
            raise ValueError()
        print('PAPER ACCEPTANCE',json.dumps(out,sort_keys=True));return 0
    except auth.Diagnostic as exc:
        print('PAPER DIAGNOSTIC',json.dumps(exc.public(),sort_keys=True))
    except (Exception,KeyboardInterrupt):
        print('PAPER UNVERIFIED | check window, journal, worker and token | no auto-restart')
    return 1
