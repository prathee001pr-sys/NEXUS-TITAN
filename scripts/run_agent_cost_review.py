"""Offline comparison of a prior-session cost guard, unchanged calls and cash."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sys

IST = timezone(timedelta(hours=5, minutes=30))
COSTS = (2, 5, 10)
WINDOW = 5
MIN_CALLS = 10


def _time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError('Timezone required')
    return stamp.astimezone(timezone.utc)


def _groups(bars, events):
    """Match one-minute next-open/close trials without inventing fills or labels."""
    if not 21 <= len(bars) <= 100000 or len(events) > len(bars):
        raise ValueError('Invalid input size')
    lookup = {}
    sessions = {}
    previous = None
    for bar in bars:
        t = _time(bar['timestamp'])
        o, c = bar['open'], bar['close']
        if (previous is not None and t <= previous) or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in (o,c)):
            raise ValueError('Invalid market chronology or prices')
        lookup[t] = (o,c)
        # A day with bars but no usable forecast must break the positive history.
        sessions.setdefault(t.astimezone(IST).date().isoformat(), [])
        previous = t
    previous = None
    for e in events:
        t, end = _time(e['predicted_at']), _time(e['resolved_at'])
        day = t.astimezone(IST).date().isoformat()
        if (end-t != timedelta(minutes=1) or t not in lookup or end not in lookup
                or end.astimezone(IST).date().isoformat() != day or (previous is not None and t <= previous)):
            raise ValueError('Invalid forecast chronology or missing bar')
        action = e['confirmation']
        if action not in ('BUY','SELL','HOLD'):
            raise ValueError('Invalid action')
        opening, closing = lookup[end]
        gross = 10000 * (closing-opening)/opening * (1 if action=='BUY' else -1 if action=='SELL' else 0)
        if not math.isfinite(gross):
            raise ValueError('Invalid derived return')
        sessions.setdefault(day, []).append((action, gross))
        previous = t
    if not any(sessions.values()):
        raise ValueError('No matched opportunities')
    return sessions


def _stats(rows, cost):
    values = [gross-cost if action!='HOLD' else 0. for action,gross in rows]
    return dict(calls=sum(action!='HOLD' for action,_ in rows), opportunities=len(rows),
                net_bps=math.fsum(values), net_bps_per_opportunity=math.fsum(values)/len(rows) if rows else None)


def cost_guard_review(bars, events, *, source):
    """A fixed research policy: require five prior profitable sessions at 10 bps.

    Keep every matched session in the evaluation after warmup, including sparse
    sessions and cash decisions. No fitting on target-session returns.
    """
    if source not in ('SYNTHETIC','USER_SUPPLIED_UNVERIFIED'):
        raise ValueError('Only unverified research sources accepted')
    groups = _groups(bars, events)
    history, evaluated = [], []
    for day, rows in groups.items():
        prior = history[-WINDOW:]
        original = {str(cost):_stats(rows,cost) for cost in COSTS}
        if len(prior)==WINDOW:
            active = all(p['stress']['calls'] >= MIN_CALLS and p['stress']['net_bps'] > 0 for p in prior)
            candidate = original if active else {str(c):_stats([('HOLD',0.)]*len(rows),c) for c in COSTS}
            evaluated.append(dict(session=day, trained_through=prior[-1]['session'], retain_calls=active,
                                  original=original,candidate=candidate))
        history.append(dict(session=day,stress=original[str(max(COSTS))]))
    summaries = {}
    reasons = []
    for c in COSTS:
        key=str(c)
        total=sum(r['original'][key]['opportunities'] for r in evaluated)
        before=math.fsum(r['original'][key]['net_bps'] for r in evaluated)
        after=math.fsum(r['candidate'][key]['net_bps'] for r in evaluated)
        summaries[key]=dict(opportunities=total,original_net_bps=before,candidate_net_bps=after,cash_net_bps=0.,
                           original_bps_per_opportunity=before/total if total else None,
                           candidate_bps_per_opportunity=after/total if total else None,
                           original_calls=sum(r['original'][key]['calls'] for r in evaluated),
                           candidate_calls=sum(r['candidate'][key]['calls'] for r in evaluated),
                           negative_candidate_sessions=sum(r['candidate'][key]['net_bps']<0 for r in evaluated))
        if after<=max(before,0.):
            reasons.append('NO_GAIN_VS_ORIGINAL_AND_CASH_AT_'+key+'BPS')
    if sum(bool(r['original']['10']['opportunities']) for r in evaluated)<20:
        reasons.append('INSUFFICIENT_EVALUATED_SESSIONS')
    return dict(schema='titan.agent.cost-guard-review.v2',source=source,policy=dict(prior_sessions=WINDOW,
                minimum_calls_per_prior_session=MIN_CALLS,roundtrip_cost_bps=COSTS,stress_cost_bps=max(COSTS)),
                total_sessions=len(groups),evaluated_sessions=len(evaluated),
                zero_opportunity_sessions=sum(not rows for rows in groups.values()),
                scored_sessions=sum(bool(r['original']['10']['opportunities']) for r in evaluated),warmup_sessions=min(WINDOW,len(groups)),
                evaluated=evaluated,summary=summaries,reasons=reasons,
                verdict='REJECT_OR_MORE_EVIDENCE' if reasons else 'DESCRIPTIVE_REVIEW_ONLY',
                independent_market_validation=False,operational_acceptance=False,strategy_promotion_authorized=False,
                weight_change_authorized=False,paper_order_authorized=False,live_trading_authorized=False,
                broker_orders_transmitted=0,limitations=['Equal-notional independent next-open to close proxy trials; sums are not portfolio returns.',
                    'Fixed round-trip basis point assumptions; no exchange-verified costs, margin, order book or fills.',
                    'Observed sessions with no matched forecasts break the prior positive streak. Entirely missing market days cannot be inferred.',
                    'No inference of statistical independence or profitability.'])


def main():
    root=Path(__file__).resolve().parents[1]
    sys.path[:0]=[str(root/'src'),str(root)]
    from scripts.run_agent_evaluation_v2 import load_csv,replay,_publish,_same_path
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if _same_path(args.csv,args.output):
        parser.error('Output must not overwrite input')
    rows,digest=load_csv(args.csv)
    report=cost_guard_review(rows,replay(rows),source='USER_SUPPLIED_UNVERIFIED')
    report['source_sha256']=digest
    _publish(report,args.output)
    return 0


if __name__=='__main__':
    raise SystemExit(main())
