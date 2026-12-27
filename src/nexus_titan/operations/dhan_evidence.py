"""Paper-only readiness evidence, with no mutation of journals or token vault."""
from contextlib import closing
from datetime import datetime,time
import fcntl
import getpass
import json
import os
from pathlib import Path
import sqlite3
import sys
import warnings
from nexus_titan.operations import dhan_acceptance as a, dhan_auth_manager as auth, dhan_auth_lifecycle as lifecycle, dhan_session_watch as w
from nexus_titan.data.dhan_readonly import check


def outside_market(t):
    t=auth.feed._aware(t)
    return t.weekday()>=5 or not time(8,45)<=t.time()<time(15,35)


def lifecycle_evidence(store,mode,owner_action,fresh_input,*,clock=auth.now,authorized=False):
    """Old token comes from the existing vault; fresh token is not persisted."""
    check(authorized is True and mode in ('EXPIRY','REVOKE') and outside_market(clock()))
    old=store.read()
    check(old['state']=='ACTIVE')
    def action(kind,expiry):
        check(outside_market(clock()))
        owner_action(kind,expiry)
        check(outside_market(clock()))
    def fresh():
        check(outside_market(clock()))
        value=fresh_input()
        check(outside_market(clock()))
        return value
    result=lifecycle.prove(mode,old['client'],old['token'],action,fresh,clock=clock,authorized=True)
    check(outside_market(clock()))
    return dict(result,vault_changed=False,automatic_renewal=False,owner_review_required=True,promotion=False)


def select_folder(root,day):
    check(type(day) is str and len(day)==10 and datetime.fromisoformat(day).date().isoformat()==day)
    folder=root/day
    db=folder/'events.sqlite'
    check(folder.is_dir() and not folder.is_symlink() and db.is_file() and not db.is_symlink())
    return folder


def replay_kind(folder):
    tail=w.read(folder)
    interrupted='stage' not in tail
    # Terminal open positions intentionally fail the normal replay gate.
    verified=w.read(folder,audit=True,interrupted=interrupted)
    return ('INTERRUPTED_PREFIX' if interrupted else 'COMPLETE'),verified


def match_sample(root,day,count):
    """Compare a screenshot's sample number with the audited quote journal.

    This reconstructs quote-time fields, not a historical PWA polling state.
    """
    check(type(count) is int and 1<=count<=10**7)
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        folder=select_folder(root,day)
        kind,tail=replay_kind(folder)
        check(count<=tail['samples'])
        with closing(sqlite3.connect((folder/'events.sqlite').as_uri()+'?mode=ro',uri=True)) as conn:
            # Replay has already checked sequence, canonical reports and sample count.
            entry=conn.execute("SELECT report FROM events WHERE kind='QUOTE' ORDER BY seq LIMIT 1 OFFSET ?",(count-1,)).fetchone()
        check(entry is not None)
        r=json.loads(entry[0]);stamp=auth.feed._aware(datetime.fromisoformat(r['as_of']))
        check(r['samples']==count and stamp.date().isoformat()==day and r['simulation_only'] is True and r['broker_orders_transmitted']==0)
        pos=r['position'];scores=r['scores']
        return dict(day=day,sample_ist=stamp.isoformat(timespec='seconds'),sample_epoch_ms=int(stamp.timestamp()*1000),
                    samples=count,leg=pos['leg'] if pos else None,units=pos['units'] if pos else 0,pending=r['pending'],
                    cash_paise=r['cash'],net_at_quote_paise=r['net'],fees_paise=r['fees'],closed=r['closed'],
                    action=r['action'],risk_halted=r['halted'],scores=[scores[k][x] for k in ('premium','depth') for x in ('higher','calls')],
                    replay=kind,active_position=bool(pos),broker_orders=0,paper_only=True,
                    historical_pwa_state_verified=False,android_delivery_verified=False,owner_review_required=True)


def incident(root):
    """Read-only classification under the same owner lock. Never clears a STOP."""
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        check(not (root/'latest').is_symlink())
        folder=select_folder(root,w.current(root).name)
        stop=os.path.lexists(folder/'STOP')
        kind,r=replay_kind(folder)
        pos=r['position']
        classification=('INTERRUPTED_OPEN' if pos else 'INTERRUPTED_FLAT') if kind=='INTERRUPTED_PREFIX' else 'TERMINAL_REPLAYED'
        return dict(day=folder.name,classification=classification,replay=kind,samples=r['samples'],closed=r['closed'],
                    units=pos['units'] if pos else 0,pending=bool(r['pending']),cash_paise=r['cash'],
                    net_paise=None if pos else r['net'],stop_latched=stop,risk_halted=r['halted'],
                    restart_allowed=False,operator_review_required=True,broker_orders=0,promotion=False)


def strict_preflight(root,store,clock=auth.now):
    """Use the same credential/window check as paper306 start, without starting."""
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        start=auth.feed._aware(clock())
        result=dict(day=start.date().isoformat(),paper_only=True,broker_orders=0,starts_worker=False,
                    automatic_renewal=False,exchange_calendar_verified=False,eligible=False)
        if not a.full_day_window(start):return dict(result,reason='OUTSIDE_FULL_DAY_WINDOW')
        previous=a.pre.prior_state(root,start.date())
        if previous not in ('FIRST_SESSION','PRIOR_FLAT_REPLAY_PASS'):return dict(result,reason=previous)
        # Actual worker repeats these checks after owner confirmation, not a permit.
        a.launch_credentials(root,store,start,clock=clock)
        return dict(result,eligible=True,reason='FULL_DAY_PREFLIGHT_PASS',owner_start_required=True)


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE,(0,0));os.umask(0o077)
    root=Path.cwd()/'sessions';store=auth.Store(Path.home()/'titan-research'/'auth297-private')
    try:
        args=sys.argv[1:]
        if args==['--preflight']:
            out=strict_preflight(root,store)
        elif args==['--incident']:
            out=incident(root)
        elif len(args)==3 and args[0]=='--match':
            out=match_sample(root,args[1],int(args[2]))
        elif args in (['--expiry'],['--revoke']):
            check(sys.stdin.isatty() and sys.stdout.isatty() and outside_market(auth.now()))
            mode='EXPIRY' if args==['--expiry'] else 'REVOKE'
            check(input('Profile-only lifecycle proof. Stop all token users first. Type '+mode+' > ')==mode)
            def action(kind,expiry):
                print('Old token verified active. Expiry IST:',expiry.isoformat())
                prompt='EXPIRED' if kind=='EXPIRY' else 'REVOKED'
                check(input('Owner action only, if safe. Type '+prompt+' after action > ')==prompt)
            with warnings.catch_warnings():
                warnings.simplefilter('error',getpass.GetPassWarning)
                out=lifecycle_evidence(store,mode,action,lambda:getpass.getpass('New token, same account (hidden; not saved) > '),authorized=True)
        else:raise ValueError()
        print('PAPER EVIDENCE',json.dumps(out,sort_keys=True));return 1 if out.get('eligible') is False else 0
    except auth.Diagnostic as exc:
        print('PAPER DIAGNOSTIC',json.dumps(exc.public(),sort_keys=True))
    except (Exception,KeyboardInterrupt):
        print('PAPER EVIDENCE UNVERIFIED | no automatic renewal, restart or promotion')
    return 1
