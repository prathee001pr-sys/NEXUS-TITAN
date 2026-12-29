"""341–347: owner evidence, isolated process-loss exercise, no trading execution."""
from datetime import datetime, timedelta
import fcntl
import getpass
import json
import os
from pathlib import Path
import select
import signal
import sys
from tempfile import TemporaryDirectory
from time import sleep
import warnings

from nexus_titan.data.dhan_readonly import check
from nexus_titan.data.dhan_history_batch import audit
from nexus_titan.operations import (dhan_evidence as e, dhan_daily_report as daily,
    dhan_pulse as pulse, dhan_runtime319 as runtime, dhan_signal340 as signals,
    dhan_operator325 as operator)

w = e.w
BASE = datetime(2026, 12, 28, 10, tzinfo=e.auth.feed.IST)
VERIFIED = ('P01','P02','P03','P04','P05','P06','P08','P09')
PENDING = ('P07','P10','P11','P12')


def auth_plan(root, clock=e.auth.now):
    with (root/'owner.lock').open('rb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
            busy = False
        except BlockingIOError:
            busy = True
        return dict(worker_lock_busy=busy, outside_market=e.outside_market(clock()),
                    expiry_revoke_owner_only=True, all_token_users_must_stop=True,
                    vault_read=False, vault_changed=False, lifecycle_verified=False,
                    automatic_renewal=False, paper_only=True, broker_orders=0)


def auth_proof(root, store, mode, confirm, action, fresh, clock=e.auth.now):
    # The CLI also holds the data285 lock; keep owner lock throughout prompts.
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        check(e.outside_market(clock()) and mode in ('EXPIRY','REVOKE'))
        check(confirm(mode) is True and e.outside_market(clock()))
        return e.lifecycle_evidence(store,mode,action,fresh,clock=clock,authorized=True)


def fixture(i):
    stamp = (BASE+timedelta(seconds=i*2)).isoformat()
    rows = {}
    for j, leg in enumerate(w.m.book.LEGS):
        rising = leg=='NIFTY_CE'
        bid = 10000+i*30 if rising else 10000
        rows[leg] = dict(token=101+j,lot=10,bid=bid,ask=bid+10,volume=100+i,
                         buy_qty=40 if rising else 20,sell_qty=20,
                         expiry='2026-12-29',strike='24000',traded=stamp)
    return dict(received=stamp,rows=rows)


def drill_case(n):
    check(n in (4,8))
    # No production session, credentials, sockets, worker PID, or shared locks.
    with TemporaryDirectory(prefix='titan347-fixture-') as path:
        root=Path(path); folder=root/BASE.date().isoformat()
        folder.mkdir(); (root/'owner.lock').touch(); (root/'latest').write_text(folder.name)
        rd,wr=os.pipe()
        try:
            pid=os.fork()
        except BaseException:
            os.close(rd);os.close(wr);raise
        if pid==0:
            try:
                os.close(rd)
                with (root/'owner.lock').open('rb') as lock:
                    fcntl.flock(lock,fcntl.LOCK_EX)
                    j=w.Journal(folder)
                    for i in range(1,n+1):j.observe(fixture(i))
                    os.write(wr,b'1')
                    while True:signal.pause()
            except BaseException:
                os._exit(1)
        os.close(wr)
        try:
            check(bool(select.select([rd],[],[],5)[0]) and os.read(rd,1)==b'1')
            with (root/'owner.lock').open('rb') as lock:
                try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError:pass
                else:raise ValueError('fixture not locked')
        finally:
            os.close(rd)
            try:os.kill(pid,signal.SIGKILL)
            except ProcessLookupError:pass
            _,status=os.waitpid(pid,0)
        check(os.WIFSIGNALED(status) and os.WTERMSIG(status)==signal.SIGKILL)
        # Validate persisted prefix, read-only projection and next-day launch denial.
        before=(folder/'events.sqlite').read_bytes()
        result=e.incident(root)
        expected='INTERRUPTED_OPEN' if n==4 else 'INTERRUPTED_FLAT'
        check(result['classification']==expected and result['samples']==n)
        check(result['replay']=='INTERRUPTED_PREFIX' and not result['restart_allowed'])
        screen=pulse.snapshot(root,lambda:BASE+timedelta(seconds=30))
        check(screen['state']=='INTERRUPTED' and screen['orders']==0)
        if n==4:check(screen['units']>0 and screen['net'] is None)
        else:check(screen['units']==0 and screen['closed']==1)
        try:runtime.prior(root,BASE.date()+timedelta(days=1),False)
        except ValueError:pass
        else:raise ValueError('interrupted launch unexpectedly allowed')
        check((folder/'events.sqlite').read_bytes()==before)
        return dict(classification=expected,samples=n,closed=screen['closed'],
                    units=screen['units'],display_net_paise=screen['net'],
                    signal='SIGKILL',journal_unchanged=True,lock_released=True,
                    replay='INTERRUPTED_PREFIX',next_launch_denied=True)


def recovery_drill():
    return dict(cases=[drill_case(4),drill_case(8)],scope='ISOLATED_SYNTHETIC_OS_PROCESS',
                actual_market_recovery_verified=False,real_worker_touched=False,
                auto_restart=False,broker_orders=0,promotion=False,paper_only=True)


def monitor_watch(root, emit, pause=sleep):
    # Read-only bounded polling, matching the PWA receipt, never claims Android delivery.
    previous=None
    for i in range(8):
        receipt=operator.receipt(root)
        key=(receipt['sample_epoch_ms'],receipt['samples'],receipt['state'])
        emit(dict(observation=i+1,changed=previous is not None and previous!=key,**receipt))
        previous=key
        if i<7:pause(2)


def daily_evidence(root):
    r=daily.report(root)
    fields=('day','replay','eligible_full_session','samples','missing_minutes','normal_end','net_paise','closed')
    return dict(sessions=[{k:x[k] for k in fields if k in x} for x in r['sessions']],
                eligible=r['eligible'],partial=r['partial'],unverified_days=r['unverified_days'],
                required_days=r['required_days'],days_threshold_met=r['days_threshold_met'],
                owner_verification_required=True,broker_orders=0,paper_only=True,promotion=False)


def gate_audit(root):
    r=daily_evidence(root)
    return dict(verified_baseline=list(VERIFIED),pending=list(PENDING),
                verified_checks=len(VERIFIED),total_checks=12,percent=66.67,
                eligible_days=r['eligible']['days'],required_days=r['required_days'],
                threshold_observed=r['days_threshold_met'],owner_verification_required=True,
                automatic_gate_updates=False,live_trading_authorized=False,
                paper_only=True,broker_orders=0,promotion=False)


def history_check(root):
    r=audit(root)
    return dict(archive=r,acquisition=False,option_execution_evidence=False,
                paper_session_credit=False,broker_orders=0,promotion=False)


def evolve_check(root):
    r=signals.report(root)
    return dict(eligible_days=r['eligible']['days'],partial_days=r['partial']['days'],
                excluded_days=r['excluded_days'],required_days=r['required_days'],
                chronological_description_available=r['descriptive_final_day'] is not None,
                independent_holdout_proven=False,predictive_edge_proven=False,
                policy_selected=False,weights_changed=False,promotion=False,
                paper_only=True,broker_orders=0)


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE,(0,0));os.umask(0o077)
    root=Path.cwd()/'sessions'
    def emit(out):print('PAPER EVIDENCE 347',json.dumps(out,sort_keys=True,allow_nan=False),flush=True)
    try:
        args=sys.argv[1:]
        if args==['--auth-plan']:out=auth_plan(root)
        elif args in (['--auth-expiry'],['--auth-revoke']):
            check(sys.stdin.isatty() and sys.stdout.isatty())
            mode='EXPIRY' if args==['--auth-expiry'] else 'REVOKE'
            def confirm(kind):
                return input('OFF MARKET ONLY. Stop all token users first. Type '+kind+' > ')==kind
            def action(kind,expiry):
                print('Old profile active. Expiry IST:',expiry.isoformat())
                word='EXPIRED' if kind=='EXPIRY' else 'REVOKED'
                check(input('Owner action only, if safe. Type '+word+' after action > ')==word)
            with warnings.catch_warnings():
                warnings.simplefilter('error',getpass.GetPassWarning)
                out=auth_proof(root,e.auth.Store(Path.home()/'titan-research'/'auth297-private'),
                               mode,confirm,action,lambda:getpass.getpass('Fresh token (hidden, not saved) > '))
        elif args==['--recovery-drill']:out=recovery_drill()
        elif args==['--monitor-watch']:monitor_watch(root,emit);return 0
        elif args==['--daily-evidence']:out=daily_evidence(root)
        elif args==['--gate-audit']:out=gate_audit(root)
        elif args==['--history-check']:out=history_check(Path.home()/'titan-research'/'history286')
        elif args==['--evolve-check']:out=evolve_check(root)
        else:raise ValueError()
        emit(out);return 0
    except e.auth.Diagnostic as exc:
        print('PAPER DIAGNOSTIC',json.dumps(exc.public(),sort_keys=True))
    except (Exception,KeyboardInterrupt):
        print('PAPER EVIDENCE 347 UNVERIFIED | no automatic renewal, restart or promotion')
    return 1
