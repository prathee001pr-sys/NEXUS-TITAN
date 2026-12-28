"""321–325: compact audited paper report and owner comparison, no mutations."""
import json
from pathlib import Path
import sys

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_session_quality as q, dhan_daily_report as d, dhan_evidence as e


def aggregate(rows):
    data = [r['economics'] for r in rows]
    fields = ('closed', 'wins', 'losses', 'breakeven_trades', 'positive_net_paise',
              'negative_net_paise', 'gross', 'fees', 'net', 'spread', 'slip', 'movement')
    totals = {k: sum(item[k] for item in data) for k in fields}
    check(totals['closed']==totals['wins']+totals['losses']+totals['breakeven_trades'])
    check(totals['net']==totals['positive_net_paise']-totals['negative_net_paise'])
    check(totals['net']==totals['movement']-totals['spread']-totals['slip']-totals['fees'])
    # Preserve exact numerator/denominator; undefined ratios remain null.
    return dict(days=len(rows), **totals,
                profit_factor_ratio=[totals['positive_net_paise'], totals['negative_net_paise']]
                if totals['negative_net_paise'] else None,
                expectancy_paise_ratio=[totals['net'], totals['closed']] if totals['closed'] else None)


def summary(root):
    report=q.report(root)
    rows=report['sessions']
    complete=[r for r in rows if r['replay']=='COMPLETE']
    eligible=[r for r in complete if r['eligible_full_session']]
    latest=rows[-1] if rows else None
    brief=None
    if latest:
        brief=dict(day=latest['day'], replay=latest['replay'],
                   full_day=latest['eligible_full_session'])
        if latest['replay']=='COMPLETE':
            brief.update(samples=latest['feed']['accepted_samples'],
                         gaps_over_5s=latest['feed']['intervals_over_5s'],
                         max_gap_ms=latest['feed']['interval_max_ms'],
                         normal_end=latest['normal_end'], net_paise=latest['net_paise'],
                         profile_failure=latest['profile_failure'])
    return dict(latest=brief, eligible=aggregate(eligible),
                partial=aggregate([r for r in complete if not r['eligible_full_session']]),
                unverified_days=report['unverified_days'], interrupted_days=report['interrupted_days'],
                required_days=3, owner_review_required=True, paper_only=True,
                predictive_edge_proven=False, promotion=False, broker_orders=0)


def receipt(root):
    out=d.health(root)
    r=out['receipt']
    return dict(**r, sample_epoch_ms=out['sample_epoch_ms'],
                sample_age_ms=out['sample_age_ms'], active_position=out['active_position'],
                android_delivery_verified=False, owner_comparison_required=True,
                restart_allowed=False)


def main():
    import os
    import resource
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    root=Path.cwd()/'sessions'
    try:
        args=sys.argv[1:]
        if args==['--summary']:
            result=summary(root)
        elif args==['--receipt']:
            result=receipt(root)
        elif len(args)==3 and args[0]=='--match':
            result=e.match_sample(root,args[1],int(args[2]))
        else:
            raise ValueError()
        print('PAPER OPERATOR',json.dumps(result,sort_keys=True))
        return 0
    except (Exception,KeyboardInterrupt):
        print('PAPER OPERATOR UNVERIFIED | read-only | no restart')
        return 1
