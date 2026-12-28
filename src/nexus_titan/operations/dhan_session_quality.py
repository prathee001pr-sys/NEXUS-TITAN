"""313–317: offline feed/recovery/realized economics and owner checklist."""
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
import fcntl
import json
import os
import re
from pathlib import Path
import sqlite3
import sys

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_acceptance as a, dhan_evidence as e
from nexus_titan.operations import dhan_session_watch as w
from nexus_titan.operations.dhan_attribution import Attribution
from nexus_titan.operations.dhan_strategy import book


def percentile(values, p):
    """Nearest-rank integer percentile; no observations means unknown."""
    check(0 < p <= 100)
    if not values:
        return None
    return sorted(values)[(len(values)*p+99)//100-1]


def quality(folder):
    kind, tail = e.replay_kind(folder)
    ages = {leg:[] for leg in book.LEGS}
    spreads = {leg:[] for leg in book.LEGS}
    intervals = []
    pauses = Counter()
    gap_causes = Counter()
    actions = Counter()
    audit = Attribution()
    last = None
    pause_group = False
    paused_with_position = False
    groups = resumed = prequote = resumed_open = gap_exits = 0
    vetoes = long_intervals = 0
    with closing(sqlite3.connect((folder/'events.sqlite').as_uri()+'?mode=ro',uri=True)) as conn:
        for event_kind, raw, saved in conn.execute('SELECT kind,snapshot,report FROM events ORDER BY seq'):
            snap, row = json.loads(raw), json.loads(saved)
            audit.event(snap,row)
            if event_kind=='PAUSE':
                pauses[row['action']]+=1
                if row.get('gap'):
                    gap_causes[row['gap']]+=1
                if not pause_group:
                    groups+=1
                    prequote+=last is None
                    pause_group=True
                    paused_with_position=bool(row['position'])
                continue
            if event_kind!='QUOTE':
                continue
            stamp=datetime.fromisoformat(snap['received'])
            check(stamp.date().isoformat()==folder.name)
            if last is not None:
                delta=stamp-last
                intervals.append(delta//timedelta(milliseconds=1))
                long_intervals+=delta>timedelta(seconds=5)
            if pause_group:
                resumed+=1
                if paused_with_position:
                    resumed_open+=1
                    check(row['action'] in ('GAP_EXIT','LOSS_LIMIT'))
                pause_group=False
            last=stamp
            actions[row['action']]+=1
            gap_exits+=row['action']=='GAP_EXIT'
            vetoes+=row['action'] in ('VETO_RISK','VETO_QUOTE')
            for leg,q in snap['rows'].items():
                age=(stamp-datetime.fromisoformat(q['traded']))//timedelta(milliseconds=1)
                spread=q['ask']-q['bid']
                check(age>=0 and spread>=0 and q['bid']>0)
                ages[leg].append(age)
                spreads[leg].append((spread*10000+q['bid']-1)//q['bid'])
    check(sum(actions.values())==tail['samples'])
    feed=dict(accepted_samples=tail['samples'],intervals=len(intervals),
              intervals_over_5s=long_intervals,
              interval_p50_ms=percentile(intervals,50),interval_p95_ms=percentile(intervals,95),
              interval_max_ms=max(intervals,default=None),
              # No inference about missing/rejected quotes or network latency.
              legs={leg:dict(trade_age_p95_ms=percentile(ages[leg],95),
                             spread_bps_ceil_p95=percentile(spreads[leg],95)) for leg in book.LEGS})
    recovery=dict(pause_events=sum(pauses.values()),pause_groups=groups,
                  resumed_groups=resumed,unresumed_groups=groups-resumed,
                  groups_before_first_quote=prequote,resumed_with_position=resumed_open,
                  gap_exits=gap_exits,causes=dict(pauses),gap_labels=dict(gap_causes),
                  process_recovery_proven=False)
    result=dict(day=folder.name,replay=kind,feed=feed,recovery=recovery,
                actions=dict(actions),broker_orders=0,eligible_full_session=False,
                paper_only=True,promotion=False)
    if kind!='COMPLETE':
        return dict(result,open_units=(tail['position'] or {}).get('units',0),
                    net_paise=None,economics=None,normal_end=False)
    record=a.session_record(folder)
    costs=audit.finish(tail,vetoes)
    totals=costs['totals']
    check(totals['net']==record['net_paise'])
    by_leg={}
    for leg in book.LEGS:
        trades=[t for t in costs['trades'] if t['leg']==leg]
        by_leg[leg]=dict(closed=len(trades),wins=sum(t['net']>0 for t in trades),
                         net_paise=sum(t['net'] for t in trades),
                         break_even_movement_paise=sum(t['spread']+t['slip']+t['fees'] for t in trades))
    positive=sum(max(t['net'],0) for t in costs['trades'])
    negative=sum(max(-t['net'],0) for t in costs['trades'])
    check(positive-negative==totals['net'])
    economics=dict(positive_net_paise=positive,negative_net_paise=negative,
                   breakeven_trades=sum(t['net']==0 for t in costs['trades']),**totals,closed=tail['closed'],wins=sum(t['net']>0 for t in costs['trades']),
                   losses=sum(t['net']<0 for t in costs['trades']),
                   break_even_movement_paise=totals['spread']+totals['slip']+totals['fees'],
                   gross_positive_net_nonpositive=costs['erased_by_fees'],by_leg=by_leg,
                   next_bid_counts=tail['scores'],predictive_edge_proven=False)
    reason=tail.get('reason')
    safe_reason=(reason if isinstance(reason,str) and
                 re.fullmatch(r'PROFILE_(?:HTTP_[1-5][0-9]{2}|HTTP_ERROR|TLS|TIMEOUT|DNS|TRANSPORT|VALIDATION)',reason)
                 and tail.get('stage') in ('PROFILE','REAUTH') else None)
    return dict(result,profile_failure=safe_reason,eligible_full_session=record['eligible_full_session'],
                normal_end=record['normal_end'],missing_minutes=record['missing_minutes'],
                event_sha256=record['event_sha256'],net_paise=record['net_paise'],economics=economics)


def report(root):
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        rows=[]
        for item in sorted(root.iterdir()):
            try:
                if date.fromisoformat(item.name).isoformat()!=item.name:
                    continue
            except ValueError:
                continue
            try:
                rows.append(quality(e.select_folder(root,item.name)))
            except Exception:
                rows.append(dict(day=item.name,replay='UNVERIFIED',eligible_full_session=False))
        eligible=[row for row in rows if row['eligible_full_session']]
        return dict(sessions=rows,eligible_days=len(eligible),required_days=3,
                    days_threshold_met=len(eligible)>=3,
                    eligible_net_paise=sum(row['net_paise'] for row in eligible),
                    unverified_days=sum(row['replay']=='UNVERIFIED' for row in rows),
                    interrupted_days=sum(row['replay']=='INTERRUPTED_PREFIX' for row in rows),
                    owner_verification_required=True,continuous_feed_proven=False,
                    live_trading_authorized=False,broker_orders=0,promotion=False)


def precheck(root,clock=w.now):
    """Local-only checklist. Never checks tokens or grants a launch permit."""
    with (root/'owner.lock').open('rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        now=a.auth.feed._aware(clock())
        prior=a.pre.prior_state(root,now.date())
        return dict(day=now.date().isoformat(),check_ist=now.isoformat(),
                    start_window=a.full_day_window(now),prior=prior,
                    prior_clear=prior in ('FIRST_SESSION','PRIOR_FLAT_REPLAY_PASS'),
                    exchange_calendar_verified=False,profile_verified=False,
                    owner_preflight_required=True,starts_worker=False,
                    restart_allowed=False,broker_orders=0,paper_only=True,promotion=False)


def main():
    import resource
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=Path.cwd()/'sessions'
    try:
        args=sys.argv[1:]
        if args==['--report']:
            out=report(root)
        elif args==['--precheck']:
            out=precheck(root)
        else:
            raise ValueError()
        print('PAPER QUALITY',json.dumps(out,sort_keys=True))
        return 0
    except (Exception,KeyboardInterrupt):
        print('PAPER QUALITY UNVERIFIED | read-only | no restart')
        return 1
