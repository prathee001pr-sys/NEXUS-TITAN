"""Read-only paper operations diagnostics (310–312). Never start a worker."""
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
import fcntl
import json
from pathlib import Path
import sqlite3
import sys
from time import sleep

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_acceptance as a, dhan_session_watch as w
from nexus_titan.operations.dhan_attribution import Attribution
from nexus_titan.operations.dhan_strategy import book


def health(root, clock=w.now):
    out = a.monitor_receipt(root, clock)
    r = out['receipt']
    age = None if out['sample_epoch_ms'] is None else out['check_epoch_ms']-out['sample_epoch_ms']
    check(age is None or age >= 0)
    return dict(**out, sample_age_ms=age,
                sample_today=r['sample_ist'] is not None and r['sample_ist'][:10]==r['check_ist'][:10],
                feed_fresh=r['state']=='FRESH',
                operator_attention=r['state']!='FRESH',
                restart_allowed=False, promotion=False)


def watch(root, emit, clock=w.now, pause=sleep):
    """Six observations, no provider calls or automatic recovery."""
    previous = None
    for i in range(6):
        out = health(root, clock)
        now = (out['receipt']['state'], out['sample_epoch_ms'], out['receipt']['samples'])
        emit(dict(observation=i+1, changed=previous is not None and now!=previous, **out))
        previous = now
        if i<5:
            pause(2)


def daily(folder):
    record = a.session_record(folder)
    audit = Attribution()
    legs = {leg:dict(samples=0, trade_age_ms_max=0, spread_paise_max=0,
                     spread_bps_ceil_max=0) for leg in book.LEGS}
    pauses = Counter()
    vetoes = 0
    with closing(sqlite3.connect((folder/'events.sqlite').as_uri()+'?mode=ro',uri=True)) as conn:
        for kind, raw, saved in conn.execute('SELECT kind,snapshot,report FROM events ORDER BY seq'):
            snap, row = json.loads(raw), json.loads(saved)
            audit.event(snap, row)
            vetoes += row['action'] in ('VETO_RISK','VETO_QUOTE')
            if kind=='PAUSE':
                pauses[row['action']]+=1
            if kind!='QUOTE':
                continue
            received = datetime.fromisoformat(snap['received'])
            for leg, q in snap['rows'].items():
                item = legs[leg]
                age = (received-datetime.fromisoformat(q['traded']))//timedelta(milliseconds=1)
                spread = q['ask']-q['bid']
                check(age>=0 and spread>=0 and q['bid']>0)
                item['samples']+=1
                item['trade_age_ms_max']=max(item['trade_age_ms_max'],age)
                item['spread_paise_max']=max(item['spread_paise_max'],spread)
                item['spread_bps_ceil_max']=max(item['spread_bps_ceil_max'],
                                                (spread*10000+q['bid']-1)//q['bid'])
    check(all(x['samples']==record['samples'] for x in legs.values()))
    check(sum(pauses.values())==record['pause_events'])
    result = audit.finish(dict(closed=record['closed'],fees=record['fees_paise'],net=record['net_paise']),vetoes)
    totals = result['totals']
    check(totals['movement']-totals['spread']-totals['slip']==totals['gross'])
    check(totals['gross']-totals['fees']==totals['net'])
    return dict(**record, accepted_quotes_only=True, feed=legs, pauses=dict(pauses),
                costs_paise=totals, wins=sum(t['net']>0 for t in result['trades']),
                losses=sum(t['net']<0 for t in result['trades']),
                vetoes=result['vetoes'], simulated_execution_only=True)


def report(root):
    """One shared owner lock across audit and aggregation; active worker denies report."""
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        rows=[]
        for folder in sorted(root.iterdir()):
            try:
                if date.fromisoformat(folder.name).isoformat()!=folder.name:
                    continue
            except ValueError:
                continue
            try:
                rows.append(daily(folder))
            except Exception:
                rows.append(dict(day=folder.name,replay='UNVERIFIED',eligible_full_session=False))
        verified=[r for r in rows if r['replay']=='PASS']
        eligible=[r for r in verified if r['eligible_full_session']]
        def totals(items):
            return dict(days=len(items),closed=sum(r['closed'] for r in items),
                        net_paise=sum(r['net_paise'] for r in items),
                        fees_paise=sum(r['fees_paise'] for r in items))
        return dict(sessions=rows, verified=totals(verified), eligible=totals(eligible),
                    partial=totals([r for r in verified if not r['eligible_full_session']]),
                    unverified_days=len(rows)-len(verified), required_days=3,
                    days_threshold_met=len(eligible)>=3, continuous_feed_proven=False,
                    owner_verification_required=True, paper_only=True, broker_orders=0,
                    promotion=False, live_trading_authorized=False)


def main():
    import os
    import resource
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=Path.cwd()/'sessions'
    def emit(value):
        print('PAPER DAILY',json.dumps(value,sort_keys=True),flush=True)
    try:
        args=sys.argv[1:]
        if args==['--health']:
            emit(health(root))
        elif args==['--watch']:
            watch(root,emit)
        elif args==['--report']:
            emit(report(root))
        else:
            raise ValueError()
        return 0
    except (Exception,KeyboardInterrupt):
        print('PAPER DAILY UNVERIFIED | read-only | no auto-restart')
        return 1
