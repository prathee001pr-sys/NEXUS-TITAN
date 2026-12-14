"""Research-only session-level calibration and EVOLVE review; never grants authority."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
IST = timezone(timedelta(hours=5, minutes=30))
ALPHAS = (0., .25, .5, .75, 1.)
WARMUP = 5
WINDOW = 20
MIN_SESSIONS = 20
BLOCKS = (2, 5, 10)
RESAMPLES = 1000


def _mean(values):
    return math.fsum(values) / len(values) if values else None


def _stamp(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() is None:
        raise ValueError('Timezone-aware event timestamp required')
    return t.astimezone(timezone.utc)


def _probability(action, score):
    if action not in ('BUY', 'SELL', 'HOLD') or type(score) not in (float, int) or not math.isfinite(score) or not .5 <= score <= 1:
        raise ValueError('Invalid confirmation action/confidence')
    return .5 if action == 'HOLD' else score if action == 'BUY' else 1-score


def _loss(p, y, alpha):
    return (.5 + alpha*(p-.5) - y)**2


def _session_rows(events):
    """Keep all nonflat opportunities, including abstentions; reject malformed chronology."""
    sessions = {}
    previous = None
    last_resolution = None
    count = 0
    for e in events:
        count += 1
        if count > 100000:
            raise ValueError('Event bound exceeded')
        t, end = _stamp(e['predicted_at']), _stamp(e['resolved_at'])
        if (end-t != timedelta(minutes=1) or (previous is not None and t <= previous)
                or (last_resolution is not None and t < last_resolution)
                or t.astimezone(IST).date() != end.astimezone(IST).date()):
            raise ValueError('Invalid chronology or session boundary')
        previous, last_resolution = t, end
        day = t.astimezone(IST).date().isoformat()
        action, score, y = e['confirmation'], e['confirmation_score'], e['up']
        p = _probability(action, score)
        if y is not None and type(y) is not bool:
            raise ValueError('Boolean or flat target required')
        if e.get('calibrated') != action:
            raise ValueError('Calibration must preserve actions')
        q = _probability(action, e['calibrated_score'])
        regime = e.get('observed_regime', 'UNKNOWN')
        if type(regime) is not str or not 1 <= len(regime) <= 64:
            raise ValueError('Invalid observed regime')
        bucket = sessions.setdefault(day, [])
        bucket.append((t.isoformat(), end.isoformat(), action, p, q, y, regime))
    if not sessions:
        raise ValueError('No evaluation events')
    return sessions


def _bootstrap(deltas, block):
    """Circular moving-block bootstrap over whole sessions, not individual bars."""
    if len(deltas) < max(MIN_SESSIONS, 4*block):
        return None
    rng = random.Random(90431+block)
    n = len(deltas)
    means = []
    for _ in range(RESAMPLES):
        sample = []
        while len(sample) < n:
            start = rng.randrange(n)
            sample.extend(deltas[(start+i)%n] for i in range(block))
        means.append(math.fsum(sample[:n])/n)
    means.sort()
    return [means[24], means[974]]


def session_benchmark(events, *, source):
    """Select a confidence shrinkage using prior complete sessions only.

    No changes to signal direction, trading thresholds, runtime state or weights.
    Compare all policies on exactly the same post-warmup opportunities.
    """
    if source not in ('SYNTHETIC', 'USER_SUPPLIED_UNVERIFIED'):
        raise ValueError('Unverified research sources only')
    sessions = _session_rows(events)
    prior = []
    scored = []
    regimes = {}
    sha = hashlib.sha256()
    excluded = Counter()
    for day, rows in sessions.items():
        sha.update(json.dumps([day, rows], allow_nan=False, separators=(',', ':')).encode()+b'\n')
        usable = [r for r in rows if r[5] is not None]
        if len(usable) < 30 or sum(r[2] != 'HOLD' for r in usable) < 10:
            excluded['INSUFFICIENT_SESSION_CALLS'] += 1
            continue
        losses = {a: _mean([_loss(r[3], r[5], a) for r in usable]) for a in ALPHAS}
        if len(prior) < WARMUP:
            excluded['WARMUP'] += 1
        else:
            history = prior[-WINDOW:]
            # Tie-break to neutral: no claim of evidence for stronger confidence.
            alpha = min(ALPHAS, key=lambda a: (_mean([v[a] for _, v in history]), a))
            row = dict(session=day, alpha=alpha, trained_through=history[-1][0],
                       opportunities=len(usable), directional=sum(r[2]!='HOLD' for r in usable),
                       baseline=losses[1.], neutral=losses[0.], fixed_half=losses[.5],
                       previous_calibration=_mean([(r[4]-r[5])**2 for r in usable]), selected=losses[alpha])
            scored.append(row)
            for r in usable:
                bucket = regimes.setdefault(r[6], [])
                bucket.append((_loss(r[3], r[5], 1.), _loss(r[3], r[5], alpha), day))
        prior.append((day, losses))
    keys = ('baseline', 'neutral', 'fixed_half', 'previous_calibration', 'selected')
    overall = {k: _mean([r[k] for r in scored]) for k in keys}
    # A session receives equal weight; clustered uncertainty remains descriptive.
    comparisons = {}
    for key in keys[:-1]:
        deltas = [r['selected']-r[key] for r in scored]
        comparisons[key] = dict(mean_delta=_mean(deltas), better_sessions=sum(d < 0 for d in deltas),
                                worse_sessions=sum(d > 0 for d in deltas),
                                intervals={str(b): _bootstrap(deltas,b) for b in BLOCKS})
    by_regime = {k: dict(samples=len(v), sessions=len({r[2] for r in v}),
                         baseline=_mean([r[0] for r in v]), selected=_mean([r[1] for r in v])) for k,v in sorted(regimes.items())}
    reasons = []
    if len(scored) < MIN_SESSIONS:
        reasons.append('INSUFFICIENT_SESSIONS')
    if scored:
        if overall['selected'] >= min(overall[k] for k in keys[:-1]):
            reasons.append('NO_GAIN_VS_STRONGEST_MATCHED_CONTROL')
        if any(v['selected'] > v['baseline'] + 1e-12 for v in by_regime.values() if v['samples'] >= 30):
            reasons.append('OBSERVED_REGIME_REGRESSION')
        if any(interval is None or interval[1] >= 0 for c in comparisons.values() for interval in c['intervals'].values()):
            reasons.append('UNCERTAIN_SESSION_LEVEL_GAIN')
    return dict(schema='titan.agent-session-review.v1', source=source, cohort_sha256=sha.hexdigest(),
                policy=dict(warmup_sessions=WARMUP, trailing_sessions=WINDOW, alphas=ALPHAS,
                            minimum_scored_sessions=MIN_SESSIONS, minimum_sessions_all_intervals=4*max(BLOCKS),
                            bootstrap_blocks=BLOCKS, resamples=RESAMPLES),
                total_sessions=len(sessions), evaluated_sessions=len(scored), excluded=dict(excluded),
                opportunities=sum(r['opportunities'] for r in scored), directional=sum(r['directional'] for r in scored),
                mean_session_brier=overall, comparisons=comparisons, observed_regimes=by_regime, sessions=scored,
                reasons=reasons, verdict='REJECT_OR_MORE_EVIDENCE' if reasons else 'DESCRIPTIVE_REVIEW_ONLY',
                independent_market_validation=False, strategy_promotion_authorized=False,
                weight_change_authorized=False, paper_order_authorized=False, live_trading_authorized=False,
                operational_acceptance=False, broker_orders_transmitted=0,
                limitations=['Session eligibility depends on original calls, not selected confidence.',
                             'Bootstrap intervals are descriptive, not proof of independence or multiple-test adjusted.',
                             'Same actions: no P&L improvement inferred. No market authentication.'])


def diagnostic_priorities(store, identities):
    """Use existing integrity-checked EVOLVE lineage; never write or promote."""
    if not 1 <= len(identities) <= 25 or len(set(identities)) != len(identities):
        raise ValueError('Expected 1–25 distinct diagnostic IDs')
    groups = {}
    for identity in sorted(identities):
        if not re.fullmatch(r'diagnostic-trial:[0-9a-f]{64}', identity):
            raise ValueError('Invalid diagnostic ID')
        review = store.diagnostic_trial_review(identity)
        if (review['independent_evidence_count'] != 0 or review['human_review_required'] is not True
                or review['strategy_promotion_authorized'] is not False or review['weight_change_authorized'] is not False):
            raise ValueError('Unexpected diagnostic authority')
        trial = review['trial']
        reasons = trial['reasons']
        if type(reasons) is not list or any(type(r) is not str or not 1 <= len(r) <= 128 for r in reasons):
            raise ValueError('Invalid diagnostic reasons')
        for reason in sorted(set(reasons)):
            item = groups.setdefault(reason, dict(learning_ids=set(), trial_ids=[], parent_ids=set()))
            item['learning_ids'].add(review['learning_id'])
            item['trial_ids'].append(identity)
            item['parent_ids'].add(trial.get('parent_proposal_id', identity))
    priorities = [dict(reason=k, trial_ids=v['trial_ids'], learning_ids=sorted(v['learning_ids']),
                       distinct_root_proposals=len(v['parent_ids']),
                       recurring_across_records=len(v['learning_ids'])>1) for k,v in groups.items()]
    priorities.sort(key=lambda r: (-len(r['learning_ids']), -r['distinct_root_proposals'], r['reason']))
    return dict(schema='titan.evolve.diagnostic-priority.v1', priorities=priorities,
                distinct_input_trials=len(identities), independent_evidence_count=0,
                human_review_required=True, strategy_promotion_authorized=False, weight_change_authorized=False,
                paper_order_authorized=False, live_trading_authorized=False, broker_orders_transmitted=0)


def _synthetic_sessions():
    """Eighty-one synthetic IST dates, no calendar or exchange authenticity."""
    from scripts.run_agent_evaluation_v2 import _stress_bars
    rows = []
    anchor = datetime(2026, 6, 2, 3, 45, tzinfo=timezone.utc)
    regimes = ('UP', 'RANDOM', 'REVERSAL', 'DOWN', 'HIGH_VOL')
    for day in range(81):
        for minute, bar in enumerate(_stress_bars(62003 + day, regimes[day % len(regimes)])):
            rows.append(dict(bar, timestamp=(anchor + timedelta(days=day, minutes=minute)).isoformat()))
    return rows


def integrated_review(rows, source):
    from scripts.run_agent_evaluation_v2 import replay, _digest
    from scripts.run_agent_cost_review import cost_guard_review
    events = replay(rows)
    predictions = _digest([(e['predicted_at'],e['confirmation'],e['confirmation_score']) for e in events])
    if source == 'SYNTHETIC' and (
            _digest(rows) != '491e634e7ad24c89280d8918855c4e41fb6b5df89618cd2fd42b1206a76030e7'
            or predictions != 'ee9001ad3e99060a50e0ed8a83f49ad79b857406aae81ca25cae4f93ffc632e8'):
        raise ValueError('Frozen synthetic session inputs or forecasts changed')
    costs = cost_guard_review(rows, events, source=source, experiment=True)
    experiment = costs.pop('experiment')
    experiment['forecast_sha256'] = predictions
    return dict(session_review=session_benchmark(events, source=source),
                cost_review=costs, experiment=experiment)


def main():
    sys.path[:0] = [str(ROOT/'src'), str(ROOT)]
    from scripts.run_agent_evaluation_v2 import load_csv, _publish, _same_path
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument('--csv', type=Path)
    inputs.add_argument('--synthetic', action='store_true', help='Replay pinned synthetic stress sessions')
    parser.add_argument('--checkpoint', action='store_true', help='Record the bounded experiment in the learning DB')
    parser.add_argument('--learning-db', type=Path)
    parser.add_argument('--trial', nargs='+')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.checkpoint and not (args.csv or args.synthetic):
        parser.error('--checkpoint requires session inputs')
    if bool(args.learning_db) != bool(args.trial or args.checkpoint) or not (args.csv or args.synthetic or args.trial):
        parser.error('Provide session inputs and/or a learning DB with trial IDs or --checkpoint')
    protected = [p for p in (args.csv, args.learning_db) if p is not None]
    if args.learning_db:
        protected += [Path(str(args.learning_db.resolve())+s) for s in ('-wal','-shm','-journal')]
    if (any(_same_path(args.output, p) for p in protected)
            or (args.csv and any(_same_path(args.csv, p) for p in protected[1:]))):
        parser.error('Output, market data and learning database must be separate')
    report = {}
    if args.csv:
        rows, digest = load_csv(args.csv)
        report = integrated_review(rows, 'USER_SUPPLIED_UNVERIFIED')
        report['source_sha256'] = digest
    elif args.synthetic:
        report = integrated_review(_synthetic_sessions(), 'SYNTHETIC')
    if args.trial:
        from nexus_titan.self_improvement.engine import LearningStore
        from scripts.run_evolve_cohort_review import cohort_priorities
        report['diagnostics'] = cohort_priorities(LearningStore(args.learning_db, read_only=True), args.trial)
    if args.checkpoint:
        from nexus_titan.self_improvement.engine import LearningStore
        if report['experiment']['status'] != 'EVALUATED':
            parser.error('Insufficient sessions for a frozen experiment')
        report['checkpoint'] = LearningStore(args.learning_db).checkpoint_session_experiment(
            report['experiment'], args.trial or ())
    _publish(report, args.output)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
