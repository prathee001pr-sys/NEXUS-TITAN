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


def _groups(bars, events, *, include_context=False):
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
        if include_context:
            delta = closing - lookup[t][1]
            up = None if delta == 0 else delta > 0
            if (e['up'] is not up or type(e['persistent']) is not bool or
                    type(e['observed_regime']) is not str or not e['observed_regime']):
                raise ValueError('Mismatched outcome or invalid signal context')
            sessions[day].append((action, gross, e))
        else:
            sessions[day].append((action, gross))
        previous = t
    if not any(sessions.values()):
        raise ValueError('No matched opportunities')
    return sessions


def _stats(rows, cost):
    values = [gross-cost if action!='HOLD' else 0. for action,gross in rows]
    return dict(calls=sum(action!='HOLD' for action,_ in rows), opportunities=len(rows),
                net_bps=math.fsum(values), net_bps_per_opportunity=math.fsum(values)/len(rows) if rows else None)


def cost_guard_review(bars, events, *, source, experiment=False):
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
    active_sessions = sum(r['candidate']['10']['calls'] >= MIN_CALLS for r in evaluated)
    if active_sessions < 20:
        reasons.append('INSUFFICIENT_ACTIVE_SESSIONS')
    result = dict(active_sessions=active_sessions, schema='titan.agent.cost-guard-review.v2',source=source,policy=dict(prior_sessions=WINDOW,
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
    if experiment:
        result['experiment'] = _frozen_session_experiment(bars, events, source, result)
    return result


def _path_scores(records):
    """Score all targets including abstentions. Costs also include flat calls."""
    active = [r for r in records if r[0] != 'HOLD']
    resolved = [r for r in active if r[3] is not None]
    hits = sum(r[3] for r in resolved)
    nonflat = sum(r[3] is not None for r in records)
    brier = math.fsum((r[2] - r[3])**2 for r in resolved) + .25 * (nonflat-len(resolved))
    bins = {}
    for _, _, score, correct in resolved:
        bins.setdefault(min(9, int(10*score)), []).append(score - correct)
    return dict(opportunities=len(records), calls=len(active), nonflat_calls=len(resolved),
                accuracy=hits/len(resolved) if resolved else None,
                coverage=len(active)/len(records) if records else None,
                false_signals=len(resolved)-hits, net_correct=2*hits-len(resolved),
                opportunity_brier=brier/nonflat if nonflat else None,
                calibration_error=(math.fsum(abs(math.fsum(v)) for v in bins.values())/len(resolved)
                                   if resolved else None),
                net_bps={str(c):_stats([(r[0], r[1]) for r in records], c)['net_bps'] for c in COSTS})


def _frozen_session_experiment(bars, events, source, guard):
    """Fit once on the first half. Embargo one session. Score every later opportunity."""
    from nexus_titan.ai_agents.agent_system import MarketAnalystAgent
    from scripts.run_agent_evaluation_v2 import _digest, market_cohort_digest
    from scripts.run_agent_session_review import _bootstrap, _session_rows
    if source not in ('SYNTHETIC', 'USER_SUPPLIED_UNVERIFIED'):
        raise ValueError('Unverified research only')
    _session_rows(events)
    groups = _groups(bars, events, include_context=True)
    days = list(groups)
    # Do not accept a cherry-picked subset of the 20-bar replay windows.
    times = [_time(b['timestamp']) for b in bars]
    expected, consecutive = [], 0
    for i, stamp in enumerate(times):
        consecutive = consecutive+1 if i and stamp-times[i-1] == timedelta(minutes=1) else 0
        if consecutive >= 20:
            expected.append(stamp)
    if expected != [_time(e['resolved_at']) for e in events]:
        raise ValueError('Incomplete or unmatched replay windows')
    cut = (len(days)-1)//2
    if cut < WINDOW:
        return dict(status='INSUFFICIENT_SESSIONS', total_sessions=len(days),
                    minimum_sessions=2*WINDOW+1, strategy_promotion_authorized=False)
    def context(e):
        return e['observed_regime'] + ('/PERSISTENT' if e['persistent'] else '/NOISY')
    def hit(e):
        return None if e['up'] is None else (e['confirmation']=='BUY') == e['up']

    train = {}
    for day in days[:cut]:
        for action, gross, event in groups[day]:
            if action != 'HOLD':
                train.setdefault(context(event), {}).setdefault(day, []).append((gross, hit(event)))
    rules = {key:MarketAnalystAgent.research_session_rule(list(history.values()), cost_bps=5)
             for key, history in train.items()}
    controls = ('confirmation', 'fixed_persistent', 'prior_guard', 'cash',
                'fixed_half', 'previous_calibration', 'calibration_only', 'learned')
    collected = {k:[] for k in controls}
    day_scores = []
    # The rolling guard is an existing causal comparator. The experimental
    # model stays frozen even when a stress session produces a large loss.
    enabled = {row['session']:row['retain_calls'] for row in guard['evaluated']}
    sessions = days[cut+1:]
    for day in sessions:
        values = {k:[] for k in controls}
        for action, gross, event in groups[day]:
            rule = rules.get(context(event), {})
            eligible = action != 'HOLD'
            selections = dict(fixed_persistent=event['persistent'], prior_guard=enabled[day],
                              cash=False, learned=rule.get('admit', False))
            for key in controls:
                use = selections.get(key, True)
                score = event['confirmation_score']
                if key in ('learned', 'calibration_only') and rule:
                    score = rule['confidence']
                elif key == 'fixed_half':
                    score = .5 + (score-.5)/2
                elif key == 'previous_calibration':
                    score = event['calibrated_score']
                values[key].append((action, gross, score, hit(event)) if eligible and use
                                   else ('HOLD', 0., .5, hit(event)))
        row = {}
        for k, v in values.items():
            collected[k].extend(v)
            row[k] = _path_scores(v)
        day_scores.append(row)
    scores = {k:_path_scores(v) for k,v in collected.items()}
    original, learned = scores['confirmation'], scores['learned']
    reasons = []
    if original['opportunities'] == 0:
        return dict(status='NO_TEST_OPPORTUNITIES', total_sessions=len(days),
                    strategy_promotion_authorized=False)
    # Compare calibration on every call before the cost filter. Retention
    # cannot make a confidence-only improvement look like a direction change.
    calibration_intervals = {}
    for control in ('confirmation', 'previous_calibration', 'fixed_half', 'cash'):
        deltas = [row['calibration_only']['opportunity_brier'] - row[control]['opportunity_brier']
                  for row in day_scores if row['confirmation']['opportunity_brier'] is not None]
        calibration_intervals[control] = _bootstrap(deltas, 5)
    calibration_reasons = ['UNCERTAIN_BRIER_GAIN_VS_'+name.upper()
                           for name, interval in calibration_intervals.items()
                           if not interval or interval[1] >= 0]
    calibrated = scores['calibration_only']
    if (calibrated['calibration_error'] is None or calibrated['nonflat_calls'] < 30
            or calibrated['calibration_error'] > original['calibration_error'] + 1e-12):
        calibration_reasons.append('CALIBRATION_REGRESSION_OR_INSUFFICIENT_SUPPORT')
    active_days = sum(row['learned']['calls'] > 0 for row in day_scores)
    if active_days < 20 or learned['nonflat_calls'] < 30:
        reasons.append('INSUFFICIENT_ACTIVE_SUPPORT')
    if learned['calls'] * 2 < original['calls']:
        reasons.append('COVERAGE_COLLAPSE')
    if learned['net_correct'] < original['net_correct']:
        reasons.append('NET_CORRECT_LOSS')
    if (learned['opportunity_brier'] is None or
            learned['opportunity_brier'] >= min(scores[k]['opportunity_brier'] for k in controls[:-1])):
        reasons.append('NO_BRIER_GAIN_VS_CONTROLS')
    if (learned['calibration_error'] is None or
            learned['calibration_error'] > original['calibration_error'] + 1e-12):
        reasons.append('CALIBRATION_REGRESSION')
    intervals = {}
    for cost in map(str, COSTS):
        best = max(controls[:-1], key=lambda k:scores[k]['net_bps'][cost])
        if learned['net_bps'][cost] <= scores[best]['net_bps'][cost] + 1e-9:
            reasons.append('NO_GAIN_VS_CONTROLS_AT_'+cost+'BPS')
        intervals[cost] = _bootstrap([r['learned']['net_bps'][cost]-r[best]['net_bps'][cost]
                                      for r in day_scores], 5)
        if not intervals[cost] or intervals[cost][0] <= 0:
            reasons.append('UNCERTAIN_NET_GAIN_AT_'+cost+'BPS')
    removed = [r for r, candidate in zip(collected['confirmation'], collected['learned'], strict=True)
               if r[0] != 'HOLD' and candidate[0] == 'HOLD']
    return dict(schema='titan.fo.session-experiment.v1', status='EVALUATED', source=source,
                baseline_commit='26a66d91e1a109a9b146d51e9d2f9f30877452c1',
                cohort_sha256=market_cohort_digest(bars), policy_sha256=_digest(rules), rules=rules,
                calibration_only_brier_intervals=calibration_intervals,
                calibration_only_reasons=calibration_reasons,
                training_sessions=cut, trained_through=days[cut-1], embargo=days[cut],
                first_test=sessions[0], last_test=sessions[-1], test_sessions=len(sessions),
                active_sessions=active_days, scores=scores, net_delta_intervals=intervals,
                avoided_errors=sum(r[3] is False for r in removed),
                lost_correct=sum(r[3] is True for r in removed), reasons=reasons,
                verdict='REJECT_OR_MORE_EVIDENCE' if reasons else 'DESCRIPTIVE_REVIEW_ONLY',
                independent_market_validation=False, operational_acceptance=False,
                strategy_promotion_authorized=False, weight_change_authorized=False,
                paper_order_authorized=False, live_trading_authorized=False,
                limitations=['Equal notional one-minute proxy trials at 2/5/10 bps, not portfolio P&L.',
                             'Five-session block bootstrap against the best observed control is descriptive.',
                             'One embargo date. No exchange calendar or authenticated session completeness.'])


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
