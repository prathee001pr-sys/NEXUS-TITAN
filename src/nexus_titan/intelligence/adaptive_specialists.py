"""Retrospective walk-forward specialist adaptation, never an execution policy."""
from collections import deque
from math import fsum

from .specialist_performance import canonicalize_specialist_events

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
            forecasts = event['probabilities']
            adaptive = min(1.0, max(0.0, fsum(weights[r]*forecasts[r] for r in roles)))
            equal = fsum(forecasts.values())/len(roles)
            rows.append({'event_id': event['event_id'], 'regime': event['regime'],
                         'predicted_at': event['predicted_at'], 'history_last_resolved_at': history[-1]['resolved_at'],
                         'history_count': len(history), 'history_scope': scope, 'weights': weights,
                         'adaptive_probability': adaptive, 'equal_probability': equal,
                         'outcome': event['outcome']})
        # Update only AFTER forming this event's forecast; canonical validator
        # rejects overlaps, so the history is resolved by the next prediction.
        record = {'resolved_at': event['resolved_at'],
                  'losses': {r: (event['probabilities'][r]-int(event['outcome']))**2 for r in roles}}
        local.append(record)
        global_history.append(record)

    def metrics(items):
        n = len(items)
        if not n:
            return {'samples': 0, 'adaptive_brier': None, 'equal_brier': None,
                    'neutral_brier': None, 'gain_vs_equal': None, 'gain_vs_neutral': None}
        adaptive = fsum((row['adaptive_probability']-int(row['outcome']))**2 for row in items)/n
        equal = fsum((row['equal_probability']-int(row['outcome']))**2 for row in items)/n
        return {'samples': n, 'adaptive_brier': adaptive, 'equal_brier': equal,
                'neutral_brier': 0.25, 'gain_vs_equal': equal-adaptive, 'gain_vs_neutral': 0.25-adaptive}

    overall = metrics(rows)
    groups = {}
    for row in rows:
        groups.setdefault(row['regime'], []).append(row)
    status = 'INSUFFICIENT_EVIDENCE'
    if overall['samples'] >= _MIN_HISTORY:
        status = ('HISTORICAL_GAIN_FOR_REVIEW' if overall['gain_vs_equal'] >= _MIN_GAIN
                  and overall['gain_vs_neutral'] >= _MIN_GAIN else 'NO_DEMONSTRATED_GAIN')
    return {'schema': 'titan.adaptive-specialists.v1', 'event_definition': definition,
            'input_sha256': digest, 'roles': roles, 'policy': {'min_history': _MIN_HISTORY,
            'window': _WINDOW, 'uniform_shrinkage': _SHRINKAGE, 'loss_smoothing': _SMOOTHING,
            'min_descriptive_gain': _MIN_GAIN}, 'status': status,
            'warmup_events': len(events)-len(rows), 'overall': overall,
            'by_regime': {k: metrics(v) for k,v in sorted(groups.items())}, 'evaluated_events': rows,
            'independent_source_verified': False, 'weight_change_authorized': False,
            'strategy_promotion_authorized': False, 'live_trading_authorized': False,
            'limitations': ['Historical simulated adaptation; input timestamps and outcomes are unverified.',
                            'A descriptive Brier gain is not statistical significance or trading profitability.',
                            'No runtime weight, strategy, risk or permission changes; independent prospective review required.']}
