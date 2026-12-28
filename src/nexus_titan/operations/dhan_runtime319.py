"""Guarded system dependency and explicit one-time zero-quote CONNECT retry."""
from datetime import datetime, time
import fcntl
import importlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from time import monotonic, sleep
from nexus_titan.data import dhan_readonly as feed
from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_acceptance as a, dhan_partial as p
from nexus_titan.operations import dhan_auth_manager as auth, dhan_session_watch as w


SYSTEM = Path('/usr/lib/python3/dist-packages')


def trusted_path(path):
    # No user-writable package path or symlink. The system package is installed
    # by the owner via the distro package manager, not fetched by TITAN.
    for item in (path,*path.parents):
        info=item.lstat()
        check(info.st_uid==0 and not info.st_mode & 0o022 and not item.is_symlink())
    return path


def dependency():
    path=trusted_path(SYSTEM)
    check(path.is_dir())
    package=trusted_path(path/'websocket')
    init=trusted_path(package/'__init__.py')
    check(stat.S_ISREG(init.stat().st_mode))
    check('websocket' not in sys.modules or Path(sys.modules['websocket'].__file__)==init)
    if str(path) not in sys.path:
        sys.path.insert(0,str(path))
    mod=importlib.import_module('websocket')
    check(Path(mod.__file__)==init and callable(mod.create_connection))
    trace=getattr(mod,'isEnabledForTrace',None)
    if trace is None:
        from websocket._logging import isEnabledForTrace as trace
    check(trace() is False)
    version=getattr(mod,'__version__','')
    check(type(version) is str and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',version))
    return version


def empty_connect(folder):
    check(folder.is_dir() and not folder.is_symlink()
          and (folder/'events.sqlite').is_file() and not (folder/'events.sqlite').is_symlink())
    return w.read(folder,audit=True,empty_connect=True)


def prior(root,day,retry):
    if not retry:
        state=a.pre.prior_state(root,day)
        if state=='NO_REPLAY_EVIDENCE':
            empty_connect(w.current(root))
            return 'PRIOR_EMPTY_CONNECT_REPLAY_PASS'
        check(state in ('FIRST_SESSION','PRIOR_FLAT_REPLAY_PASS'))
        return state
    check(not (root/'latest').is_symlink())
    folder=w.current(root)
    check(folder==root/day.isoformat())
    check(not any(root.glob(day.isoformat()+'-blocked-*')))
    empty_connect(folder)
    return 'SAME_DAY_EMPTY_CONNECT_REPLAY_PASS'


def window(mode,t):
    return a.full_day_window(t) if mode=='full' else p.partial_window(t)


def credentials(root,store,start,mode,clock=w.now,pause=sleep):
    current=auth.feed._aware(clock())
    check(window(mode,start) and window(mode,current) and start<=current and start.date()==current.date())
    prior(root,start.date(),mode=='retry')
    data=store.read()
    check(data['state']=='ACTIVE')
    last=current
    def verify():
        nonlocal last
        # Classify raw exceptions before auth.stage converts them to public diagnostics.
        for attempt in range(2):
            before=auth.feed._aware(clock())
            check(last<=before and before.date()==start.date() and window(mode,before))
            last=before
            try:
                return auth.profile(data['client'],data['token'],clock)
            except Exception as error:
                _,transient=w.m.profile_failure(error)
                if attempt or not transient:
                    raise
                pause(2)
                stamp=auth.feed._aware(clock())
                check(last<=stamp and stamp.date()==start.date() and window(mode,stamp))
                last=stamp
    with auth.stage('PROFILE_HEALTH'):
        checked,_,usable=verify()
    final=auth.feed._aware(clock())
    check(last<=checked<=final and final.date()==start.date() and window(mode,final)
          and usable>datetime.combine(start.date(),time(15,30),auth.feed.IST))
    return data['client'],data['token']


def probe(root,store):
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        version=dependency()
        data=store.read()
        check(data['state']=='ACTIVE')
        start=monotonic()
        ws=feed._socket(data['client'],data['token'])
        upgraded=monotonic()
        ws.close()
        closed=monotonic()
        return dict(websocket_version=version,handshake='PASS',subscriptions=0,broker_orders=0,
                    upgrade_ms=round((upgraded-start)*1000),close_ms=round((closed-upgraded)*1000),
                    connect_timeout_s=feed.CONNECT_TIMEOUT,receive_timeout_s=feed.RECEIVE_TIMEOUT,
                    paper_only=True,starts_worker=False)


def preflight(root,store,mode,clock=w.now):
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        start=auth.feed._aware(clock())
        check(window(mode,start))
        version=dependency()
        evidence=prior(root,start.date(),mode=='retry')
        credentials(root,store,start,mode,clock)
        return dict(mode=mode,reason='PREFLIGHT_PASS',day=start.date().isoformat(),
                    prior=evidence,websocket_version=version,full_day_credit_candidate=mode=='full',
                    starts_worker=False,eligible=True,paper_only=True,broker_orders=0,
                    exchange_calendar_verified=False,owner_start_required=True,automatic_renewal=False)


def launch(root,store,mode):
    check(sys.stdin.isatty() and sys.stdout.isatty() and window(mode,w.now()))
    dependency()
    prompt={'full':'FULL','partial':'PARTIAL','retry':'RETRY'}[mode]
    print('PAPER ONLY | no broker orders | explicit owner confirmation')
    check(input('Type '+prompt+' > ')==prompt)
    # w.launch repeats the lock and invokes credentials before archiving or fork.
    w.launch(root,credential_loader=lambda start:credentials(root,store,start,mode,clock=w.now))


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    os.umask(0o077)
    root=Path.cwd()/'sessions'
    vault=Path.home()/'titan-research'/'auth297-private'
    try:
        check(vault.is_dir() and not vault.is_symlink())
        store=auth.Store(vault)
        args=sys.argv[1:]
        if args==['--probe']:
            out=probe(root,store)
        elif len(args)==1 and args[0] in ('--full-preflight','--partial-preflight','--retry-preflight'):
            out=preflight(root,store,args[0][2:-10])
        elif len(args)==1 and args[0] in ('--full-start','--partial-start','--retry'):
            mode='retry' if args[0]=='--retry' else args[0][2:-6]
            launch(root,store,mode)
            return 0
        else:
            raise ValueError()
        print('PAPER RUNTIME',json.dumps(out,sort_keys=True))
        return 0
    except feed.StreamDenied as exc:
        code=exc.args[0] if exc.args else ''
        print('PAPER RUNTIME CONNECT',code if re.fullmatch(r'HANDSHAKE(?:_[1-5][0-9]{2})?',str(code)) else 'STREAM_DENIED')
    except auth.Diagnostic as exc:
        print('PAPER DIAGNOSTIC',json.dumps(exc.public(),sort_keys=True))
    except (Exception,KeyboardInterrupt) as exc:
        # Do not print exception messages/URLs, which could contain credentials.
        print('PAPER RUNTIME BLOCKED',type(exc).__name__,'| no automatic restart or orders')
    return 1
