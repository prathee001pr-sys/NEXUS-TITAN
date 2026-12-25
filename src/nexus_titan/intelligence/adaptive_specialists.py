"""Retrospective walk-forward specialist adaptation, never an execution policy."""
from collections import deque
from math import exp, fsum

from .specialist_performance import canonicalize_specialist_events, score_specialist

# Fixed before evaluation; no tuning on the evaluation events.
_MIN_HISTORY = 30
_WINDOW = 60
_SHRINKAGE = 0.5
_SMOOTHING = 0.05
_MIN_GAIN = 0.005


def evaluate_adaptive_specialists(plan: dict) -> dict:
    """Learn historical ensemble weights using only previously resolved events.

    Compare to equal weight and neutral on exactly the same post-warmup events.
    Regime histories are separate; sparse regimes fall back to global history.
    The supplied time/outcome provenance is not independently attested.
    """
    definition, roles, events, digest = canonicalize_specialist_events(plan)
    global_history = deque(maxlen=_WINDOW)
    by_regime = {}
    rows = []
    frozen_role = None
    for event in events:
        local = by_regime.setdefault(event['regime'], deque(maxlen=_WINDOW))
        if len(local) >= _MIN_HISTORY:
            history, scope = local, 'REGIME'
        elif len(global_history) >= _MIN_HISTORY:
            history, scope = global_history, 'GLOBAL'
        else:
            history, scope = global_history, 'WARMUP'
        if scope != 'WARMUP':
            losses = {r: fsum(item['losses'][r] for item in history)/len(history) for r in roles}
            strength = {r: 1.0/(_SMOOTHING + losses[r]) for r in roles}
            total = fsum(strength.values())
            weights = {r: _SHRINKAGE/len(roles) + (1-_SHRINKAGE)*strength[r]/total for r in roles}
            # The first scored event follows exactly the global warm-up.
            # Freeze its best role before looking at any scored outcome.
            if frozen_role is None:
                frozen_role = min(roles, key=losses.get)
            forecasts = event['probabilities']
            # Offline alternative: exponential weighting of cumulative Brier
            # loss, including a neutral expert. Start unseen regimes uniformly
            # instead of transferring another regime's leader into a shift.
            strengths = {r: exp(-fsum(item['losses'][r] for item in local)) for r in roles}
            neutral = exp(-.25 * len(local))
            denominator = fsum(strengths.values()) + neutral
            mixture = (fsum(strengths[r] * forecasts[r] for r in roles) + .5 * neutral) / denominator
            # Offline challenger. Only specialize after a full local warm-up.
            # Average near-ties so ordering the roster cannot change the vote.
            leaders = []
            if scope == 'REGIME' and min(losses.values()) <= .25 - _MIN_GAIN:
                leaders = [r for r in roles if losses[r] <= min(losses.values()) + _MIN_GAIN]
            specialist = fsum(forecasts[r] for r in leaders)/len(leaders) if leaders else mixture
            adaptive = min(1.0, max(0.0, fsum(weights[r]*forecasts[r] for r in roles)))
            equal = fsum(forecasts.values())/len(roles)
            rows.append({'event_id': event['event_id'], 'regime': event['regime'],
                         'predicted_at': event['predicted_at'], 'history_last_resolved_at': history[-1]['resolved_at'],
                         'history_count': len(history), 'history_scope': scope, 'weights': weights,
                         'adaptive_probability': adaptive, 'equal_probability': equal,
                         'frozen_probability': forecasts[frozen_role],
                         'local_leaders': leaders, 'local_probability': specialist,
                         'mixture_probability': mixture, 'mixture_history_count': len(local),
                         'outcome': event['outcome']})
        # Update only AFTER forming this event's forecast; canonical validator
        # rejects overlaps, so the history is resolved by the next prediction.
        record = {'resolved_at': event['resolved_at'],
                  'losses': {r: (event['probabilities'][r]-int(event['outcome']))**2 for r in roles}}
        local.append(record)
        global_history.append(record)

    # Match comparator losses to the same scored events in every regime.
    # These retrospective scores must never feed the causal loop above.
    targets = {event['event_id']: event for event in events}

    def metrics(items):
        n = len(items)

        def loss(name):
            if not n:
                return None
            return fsum((row[name] - int(row['outcome']))**2 for row in items) / n

        adaptive = loss('adaptive_probability')
        equal = loss('equal_probability')
        fixed = {r: fsum((targets[row['event_id']]['probabilities'][r] - int(row['outcome']))**2
                         for row in items)/n for r in roles} if n else {}
        return {'samples': n, 'local_brier': loss('local_probability'),
                'local_leader_events': sum(bool(row['local_leaders']) for row in items),
                'best_fixed_brier': min(fixed.values(), default=None),
                'adaptive_brier': adaptive, 'equal_brier': equal,
                'frozen_brier': loss('frozen_probability'), 'mixture_brier': loss('mixture_probability'),
                'neutral_brier': .25 if n else None, 'gain_vs_equal': equal-adaptive if n else None,
                'gain_vs_neutral': .25-adaptive if n else None}

    overall = metrics(rows)
    groups = {}
    for row in rows:
        groups.setdefault(row['regime'], []).append(row)
    by_regime = {k: metrics(v) for k, v in sorted(groups.items())}
    # A pooled win can hide a reversal after a regime shift. Compare only
    # matched, post-warmup forecasts and require support in every observed regime.
    regressions = []
    local_regressions = []
    sparse = []
    for regime, group in by_regime.items():
        if group['samples'] < _MIN_HISTORY:
            sparse.append(regime)
            continue
        best = min(group['adaptive_brier'], group['equal_brier'], group['neutral_brier'],
                   group['frozen_brier'], group['best_fixed_brier'])
        if group['mixture_brier'] > best + 1e-12:
            regressions.append(regime)
        if group['local_brier'] > min(best, group['mixture_brier']) + 1e-12:
            local_regressions.append(regime)
    status = 'INSUFFICIENT_EVIDENCE'
    if overall['samples'] >= _MIN_HISTORY:
        status = ('HISTORICAL_GAIN_FOR_REVIEW' if overall['gain_vs_equal'] >= _MIN_GAIN
                  and overall['gain_vs_neutral'] >= _MIN_GAIN else 'NO_DEMONSTRATED_GAIN')
    # Score the fixed comparators on exactly the normalized, post-warmup
    # suffix. The best retrospective role is a diagnostic, never a forecast.
    matched = events[len(events) - len(rows):]
    lanes = {role: score_specialist(matched, role) for role in roles}
    fixed_review = mixture_review = local_review = 'INSUFFICIENT_EVIDENCE'
    if rows:
        best = min(lane['brier_score'] for lane in lanes.values())
        overall['gain_vs_best_fixed_lane'] = best - overall['adaptive_brier']
        overall['mixture_gain_vs_best_fixed_lane'] = best - overall['mixture_brier']
    if len(rows) >= _MIN_HISTORY:
        fixed_review = ('DESCRIPTIVE_GAIN_ONLY' if status == 'HISTORICAL_GAIN_FOR_REVIEW'
                        and overall['gain_vs_best_fixed_lane'] >= _MIN_GAIN else 'REJECT')
        control = min(best, overall['equal_brier'], overall['adaptive_brier'], .25)
        if local_regressions or min(control, overall['mixture_brier']) - overall['local_brier'] < _MIN_GAIN:
            local_review = 'REJECT'
        elif not sparse:
            local_review = 'DESCRIPTIVE_GAIN_ONLY'
        if regressions or control - overall['mixture_brier'] < _MIN_GAIN:
            mixture_review = 'REJECT'
        elif not sparse:
            mixture_review = 'DESCRIPTIVE_GAIN_ONLY'
    return {'schema': 'titan.adaptive-specialists.v1', 'event_definition': definition,
            'input_sha256': digest, 'roles': roles, 'policy': {'min_history': _MIN_HISTORY,
            'window': _WINDOW, 'uniform_shrinkage': _SHRINKAGE, 'loss_smoothing': _SMOOTHING,
            'min_descriptive_gain': _MIN_GAIN}, 'status': status,
            'warmup_events': len(events)-len(rows), 'overall': overall,
            'frozen_role': frozen_role, 'matched_fixed_lanes': lanes,
            'fixed_lane_review': fixed_review, 'mixture_review': mixture_review,
            'by_regime': by_regime, 'evaluated_events': rows,
            'local_review': local_review, 'local_regressions': local_regressions,
            'mixture_regressions': regressions, 'underpowered_regimes': sparse,
            'independent_source_verified': False, 'weight_change_authorized': False,
            'strategy_promotion_authorized': False, 'live_trading_authorized': False,
            'limitations': ['Frozen role selected on warm-up only. Best fixed lane selected retrospectively.',
                            'Historical simulated adaptation; input timestamps and outcomes are unverified.',
                            'A descriptive Brier gain is not statistical significance or trading profitability.',
                            'No runtime weight, strategy, risk or permission changes; independent prospective review required.']}
