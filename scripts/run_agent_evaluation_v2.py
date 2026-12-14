"""Bounded offline evaluation; synthetic evidence is never market acceptance."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
from tempfile import NamedTemporaryFile
import random
import re
import sys
from time import perf_counter_ns
from collections import Counter, deque
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from nexus_titan.research.fo_regime_review import _digest
from nexus_titan.cost.charges import IndianCostConfig, calculate_indian_trade_costs
from nexus_titan.ai_agents.agent_system import MarketAnalystAgent, DeterministicRiskVetoAgent
from nexus_titan.intelligence import MarketStateBuilder, ConsensusEngine
from nexus_titan.intelligence.specialist_roles import SPECIALIST_ROLES, SpecialistEvidence, adapt_specialist_evidence
from nexus_titan.intelligence.adaptive_specialists import evaluate_adaptive_specialists
from nexus_titan.intelligence.calibration import CalibrationObservation, ProbabilityCalibrator
from nexus_titan.self_improvement.agents import EvolutionAgentContext, SelfAnalysisAgent
from nexus_titan.self_improvement.engine import LearningStore
from scripts.run_evolve_specialist_acceptance import run_acceptance

REGIMES = ('UP', 'DOWN', 'RANGE', 'REVERSAL', 'HIGH_VOL', 'RANDOM')
SEEDS = (6281, 7319, 9041)
# Separate synthetic paths for a fixed-policy audit. No selection on these seeds.
AUDIT_SEEDS = (19001, 19002, 19003)
# Disjoint from the paths used to diagnose the hard abstention filter.
CHALLENGE_SEEDS = (26141, 26143, 26147, 26149, 26153)
START = datetime(2025, 1, 1, 3, 45, tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


def synthetic(seed, regime):
    rng = random.Random(seed)
    price = 1000.
    rows = []
    for i in range(240):
        previous = price
        drift = dict(UP=.7, DOWN=-.7, RANGE=1.2*(-1)**i, REVERSAL=.8 if i < 120 else -.8, HIGH_VOL=.4, RANDOM=0)[regime]
        noise = 8 if regime == 'HIGH_VOL' else .55
        price += drift + rng.uniform(-noise, noise)
        rows.append(dict(timestamp=(START+i*MINUTE).isoformat(), open=previous, close=price,
                         high=max(previous, price)+.25, low=min(previous, price)-.25, volume=1000.))
    return rows


def load_csv(path):
    with path.open('rb') as f:
        raw = f.read(32*1024*1024+1)
    if len(raw) > 32*1024*1024:
        raise ValueError('CSV too large')
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    fields = {'timestamp','open','high','low','close','volume'}
    if len(reader.fieldnames or []) != len(fields) or set(reader.fieldnames or []) != fields:
        raise ValueError('Require exact OHLCV fields and timestamp')
    rows = []
    last = None
    for row in reader:
        if len(rows) >= 100000 or set(row) != fields or any(v is None for v in row.values()):
            raise ValueError('Invalid CSV row or limit')
        t = datetime.fromisoformat(row['timestamp'])
        if t.utcoffset() is None or (last is not None and t <= last):
            raise ValueError('Require increasing timezone-aware timestamps')
        last = t
        v = {k:float(row[k]) for k in fields-{'timestamp'}}
        if not all(math.isfinite(x) for x in v.values()) or not 0 < v['low'] <= min(v['open'],v['close']) <= max(v['open'],v['close']) <= v['high'] or v['volume'] < 0:
            raise ValueError('Invalid OHLCV')
        rows.append(v | {'timestamp':t.astimezone(timezone.utc).isoformat()})
    if len(rows) < 21:
        raise ValueError('Insufficient bars')
    return rows, hashlib.sha256(raw).hexdigest()


def market_cohort_digest(rows):
    """Use the same canonical identity in single-pass and session review."""
    canonical = hashlib.sha256()
    for row in rows:
        canonical.update(json.dumps(row, sort_keys=True, allow_nan=False).encode() + b'\n')
    return canonical.hexdigest()


def replay(rows, *, timings=None):
    """Replay the original, legacy abstention and rolling-reliability challenger.

    No fitting or runtime mutation. Score candidates on their own coverage AND
    the shared cohort; compare rule scores to neutral, not calibrated odds.
    """
    agent = MarketAnalystAgent()
    history, events = [], []
    # Reliability is conditional on observed path efficiency, never generator labels.
    resolved = {False: deque(maxlen=60), True: deque(maxlen=60)}
    confirmed = {False: deque(maxlen=60), True: deque(maxlen=60)}
    last = None
    for bar in rows:
        t = datetime.fromisoformat(bar['timestamp'])
        if last is not None and t-last != MINUTE:
            history = []
            for bucket in (*resolved.values(), *confirmed.values()):
                bucket.clear()
        if len(history) == 20:
            if timings is not None:
                started = perf_counter_ns()
            a = agent.analyze(history)
            recent = history[-1]['close']-history[-6]['close']
            direction = a.decision
            candidate = direction
            if direction in ('BUY','SELL') and ((a.directional_efficiency or 0) < .45 or (a.atr_percent or 0) >= 1.0 or recent == 0 or (recent > 0) != (direction == 'BUY')):
                candidate = 'HOLD'
            # A persistent trend can still dominate SMA20 during a reversal.
            # Withhold confirmation after two consecutive contrary closes.
            persistent = (a.directional_efficiency or 0) >= .75
            prior = resolved[persistent]
            sign = 1 if direction == 'BUY' else -1
            turning = persistent and all(
                sign * (history[i]['close'] - history[i-1]['close']) < 0 for i in (-2, -1))
            challenger = 'HOLD' if turning else direction
            # Ten neutral pseudo-observations shrink sparse histories. A weak
            # track record cannot invert a signal into an opposite forecast.
            hits = sum(prior)
            reliability = max(.5, (5 + hits) / (10 + len(prior)))
            # A Wilson lower bound above .5 is equivalent to this score test.
            # A descriptive filter only: serially dependent calls are not IID.
            supported = len(prior) >= 30 and 2 * hits - len(prior) > 1.96 * math.sqrt(len(prior))
            guarded = challenger if supported else 'HOLD'
            # A coherent path needs no history warm-up. In noisy conditions
            # shrink excess confidence continuously towards neutral instead of
            # dropping the entire cohort. Confirm a new turn against the last
            # five closes, using only bars already visible at prediction time.
            previous = history[-1]['close'] - history[-2]['close']
            conflict = sign * recent <= 0 or sign * previous < 0
            selective = 'HOLD' if conflict else direction
            efficiency = a.directional_efficiency or 0.
            selective_score = .5 + (reliability - .5) * efficiency
            confirmation, confirmation_score = agent.research_confirmation(a, previous, reliability)
            calibrated = agent.research_calibration(confirmation, efficiency, tuple(confirmed[persistent]))
            if timings is not None:
                timings.append(perf_counter_ns() - started)
            delta = bar['close']-history[-1]['close']
            events.append(dict(predicted_at=history[-1]['timestamp'],resolved_at=bar['timestamp'],
                               baseline=direction,candidate=candidate,score=a.confidence,
                               challenger=challenger, reliability=reliability, prior_calls=len(prior),
                               selective=selective, selective_score=selective_score,
                               confirmation=confirmation, confirmation_score=confirmation_score,
                               calibrated=confirmation, calibrated_score=calibrated,
                               persistent=persistent, guarded=guarded, observed_regime=a.regime or 'UNKNOWN',
                               up=None if delta == 0 else delta > 0,
                               last_move=None if previous == 0 else previous > 0))
            # Update the underlying analyst even when the challenger abstains.
            if direction in ('BUY', 'SELL') and delta != 0:
                prior.append(sign * delta > 0)
                if confirmation != 'HOLD':
                    confirmed[persistent].append(sign * delta > 0)
        history = (history+[bar])[-20:]
        last = t
    return events


def _score_key(key):
    if key == 'calibrated':
        return 'calibrated_score'
    if key == 'confirmation':
        return 'confirmation_score'
    if key == 'selective':
        return 'selective_score'
    return 'reliability' if key in ('challenger', 'guarded') else 'score'


def metrics(events, key):
    active = [e for e in events if e[key] in ('BUY','SELL')]
    scored = [e for e in active if e['up'] is not None]
    n = len(scored)
    hits = sum((e[key]=='BUY') == e['up'] for e in scored)
    baseline = sum(.5 if e['last_move'] is None else e['last_move']==e['up'] for e in scored)
    score_key = _score_key(key)
    observations = (
        CalibrationObservation(str(i), e[score_key], (e[key] == 'BUY') == e['up'],
                               datetime.fromisoformat(e['predicted_at']),
                               datetime.fromisoformat(e['resolved_at']))
        for i, e in enumerate(scored)
    )
    calibration = ProbabilityCalibrator(min_samples=30).evaluate(observations)
    return dict(eligible=len(events), decisions=dict(Counter(e[key] for e in events)), scored=n,
                flat_active=len(active)-n, coverage=len(active)/len(events) if events else None,
                hit_rate=hits/n if n else None, matched_last_move=baseline/n if n else None,
                rule_score_brier=calibration.brier_score, neutral_brier=.25 if n else None,
                confidence_ece=calibration.expected_calibration_error,
                net_correct_per_opportunity=(2*hits-n)/len(events) if events else None,
                review='DESCRIPTIVE_ONLY' if n >= 30 else 'INSUFFICIENT_EVIDENCE')


def uncertainty_review(events, key="guarded"):
    """Score every non-flat opportunity, pricing abstentions at neutral probability."""
    scored = [e for e in events if e['up'] is not None]
    active = metrics(events, key)

    def brier(key, score_key):
        if not scored:
            return None
        losses = (.25 if e[key] == 'HOLD' else
                  (e[score_key] - ((e[key] == 'BUY') == e['up'])) ** 2 for e in scored)
        return math.fsum(losses) / len(scored)

    previous = brier('challenger', 'reliability')
    guarded = brier(key, _score_key(key))
    if active['scored'] < 30:
        verdict = 'INSUFFICIENT_EVIDENCE'
    elif guarded >= min(previous, .25):
        verdict = 'REJECT'
    else:
        verdict = 'DESCRIPTIVE_GAIN_ONLY'
    return dict(comparable_events=len(scored), prior_brier=previous, guarded_brier=guarded,
                filter_only_brier=brier(key, 'reliability'),
                neutral_brier=.25 if scored else None, directional=active, verdict=verdict)


def review_challenger(events, original=None):
    """Compare like decisions and charge suppressed calls against all opportunities."""
    shared = [e for e in events if e['challenger'] in ('BUY', 'SELL')]
    if original is None:
        original = metrics(events, 'baseline')
    retained = metrics(shared, 'baseline')
    challenger = metrics(events, 'challenger')
    reasons = []
    if challenger['scored'] < 30:
        reasons.append('INSUFFICIENT_MATCHED_CALLS')
    if original['scored']:
        if (challenger['coverage'] < .9 * original['coverage']
                or challenger['scored'] < .9 * original['scored']):
            reasons.append('COVERAGE_LOSS')
        if challenger['net_correct_per_opportunity'] < original['net_correct_per_opportunity']:
            reasons.append('FEWER_NET_CORRECT')
        if challenger['scored']:
            if challenger['rule_score_brier'] >= challenger['neutral_brier']:
                reasons.append('NO_GAIN_VS_NEUTRAL')
            if challenger['hit_rate'] < original['hit_rate']:
                reasons.append('LOWER_HIT_RATE')
            if challenger['rule_score_brier'] > retained['rule_score_brier']:
                reasons.append('WORSE_MATCHED_BRIER')
            if challenger['confidence_ece'] > retained['confidence_ece']:
                reasons.append('WORSE_MATCHED_CALIBRATION')
    return dict(original=original, matched_original=retained, challenger=challenger,
                uncertainty=uncertainty_review(events),
                withheld=sum(e['baseline'] != e['challenger'] for e in events),
                rejection_reasons=reasons)


def compare(events):
    shared = [e for e in events if e['candidate'] in ('BUY','SELL')]
    original = metrics(events, 'baseline')
    retained = metrics(shared, 'baseline')
    return dict(original=original, candidate=metrics(events, 'candidate'),
                shared_original=retained, shared_candidate=metrics(shared, 'candidate'),
                walk_forward=review_challenger(events, original),
                selective_review=selective_review(events),
                confirmation=metrics(events, 'confirmation'))


def selective_review(events):
    """Evaluate signal retention and calibration on the same resolved opportunities."""
    comparison = uncertainty_review(events, 'selective')
    calls = comparison['directional']
    previous = metrics(events, 'challenger')
    retained = [e for e in events if e['selective'] != 'HOLD']
    matched = metrics(retained, 'challenger')
    reasons = []
    if calls['scored'] < 30:
        reasons.append('INSUFFICIENT_EVIDENCE')
    if calls['scored'] < .9 * previous['scored']:
        reasons.append('COVERAGE_LOSS')
    if calls['scored']:
        if comparison['guarded_brier'] >= .25:
            reasons.append('NO_GAIN_VS_NEUTRAL')
        if comparison['guarded_brier'] >= comparison['prior_brier']:
            reasons.append('NO_OPPORTUNITY_GAIN')
        if calls['rule_score_brier'] > matched['rule_score_brier']:
            reasons.append('MATCHED_CALIBRATION_REGRESSION')
        if calls['net_correct_per_opportunity'] < previous['net_correct_per_opportunity']:
            reasons.append('FEWER_NET_CORRECT')
    return dict(previous=previous, selective=calls, matched_previous=matched,
                previous_brier=comparison['prior_brier'], selective_brier=comparison['guarded_brier'],
                filter_only_brier=comparison['filter_only_brier'],
                reasons=reasons, verdict='REJECT' if reasons else 'DESCRIPTIVE_GAIN_ONLY')


def challenge_paths(regime):
    paths = {str(seed): selective_review(replay(synthetic(seed, regime))) for seed in CHALLENGE_SEEDS}
    return dict(paths=paths, reasons=sorted({r for path in paths.values() for r in path['reasons']}),
                paths_passing=sum(not path['reasons'] for path in paths.values()))


def audit_paths(regime):
    paths = {str(seed): review_challenger(replay(synthetic(seed, regime))) for seed in AUDIT_SEEDS}
    reasons = sorted({reason for path in paths.values() for reason in path['rejection_reasons']})
    if reasons:
        verdict = 'INSUFFICIENT_EVIDENCE' if reasons == ['INSUFFICIENT_MATCHED_CALLS'] else 'REJECT'
    elif all(p['challenger']['rule_score_brier'] < p['matched_original']['rule_score_brier']
             for p in paths.values()):
        verdict = 'DESCRIPTIVE_GAIN_ONLY'
    else:
        verdict = 'NO_CONSISTENT_GAIN'
    return dict(paths=paths, verdict=verdict, reasons=reasons)


BENCHMARK_PIN = '930a66c9ea245863ba4e6fce30d5d795be27aebfa191b82253a00f0659c02419'
BENCHMARK_SEEDS = (41333, 41341, 41351, 41357)
BENCHMARK_REGIMES = ('UP', 'DOWN', 'REVERSAL', 'HIGH_VOL', 'RANDOM')
COST_PIN = '572a7e4b97e99f18291ccd9004cc8ae1798f3e8c2d8c8a8b192d17156f79dfdc'
BENCHMARK_BASE = '0f862f60b21d39dcdc9aac188f45046f0608363a'


def _frozen_bars(seed, regime):
    """Synthetic one-minute test paths, integer ticks and variable turning points."""
    rng = random.Random(seed)
    turn = rng.randrange(75, 166)
    start = datetime(2026, 6, 1, 3, 45, tzinfo=timezone.utc)
    price = 20000
    rows = []
    for i in range(240):
        drift = {'UP': 14, 'DOWN': -14, 'RANDOM': 0, 'HIGH_VOL': 8,
                 'REVERSAL': 16 if i < turn else -16}[regime]
        noise = 160 if regime == 'HIGH_VOL' else 11
        previous = price
        price += drift + rng.randint(-noise, noise)
        rows.append(dict(timestamp=(start+i*MINUTE).isoformat(), open=previous/20,
                         high=(max(previous, price)+5)/20, low=(min(previous, price)-5)/20,
                         close=price/20, volume=1000.))
    return rows


def _pin_path(hasher, bars, events):
    baseline = [(e['challenger'], e['reliability'], e['selective'], e['selective_score'],
                 e['up']) for e in events]
    hasher.update(json.dumps([bars, baseline], sort_keys=True, separators=(',', ':'),
                             allow_nan=False).encode())


def _costed_calls(events, bars, key, *, risk=False):
    """One synthetic futures lot, next open to close, one adverse tick per side."""
    net = fees = peak = drawdown = false_signals = repeated = 0
    prior_error = False
    for event, bar in zip(events, bars[20:], strict=True):
        if event[key] == 'HOLD':
            continue
        buy, sell = (bar['open'], bar['close']) if event[key] == 'BUY' else (bar['close'], bar['open'])
        buy_paise, sell_paise = round(buy * 100) + 5, round(sell * 100) - 5
        charges = sum(round(calculate_indian_trade_costs(side, price / 100, 25, 'FUTURES').total_charges * 100)
                      for side, price in (('BUY', buy_paise), ('SELL', sell_paise)))
        fees += charges
        net += (sell_paise - buy_paise) * 25 - charges
        if risk:
            peak = max(peak, net)
            drawdown = max(drawdown, peak - net)
            if event['up'] is not None:
                error = (event[key] == 'BUY') != event['up']
                false_signals += error
                repeated += error and prior_error
                prior_error = error
    result = {'fees_paise': fees, 'net_paise': net}
    if risk:
        result.update(drawdown_paise=drawdown, false_signals=false_signals,
                      consecutive_wrong_pairs=repeated)
    return result


def _benchmark_metrics(events, key, costs):
    report = metrics(events, key)
    n = sum(e['up'] is not None for e in events)
    loss = (report['rule_score_brier'] or 0.) * report['scored']
    hits = sum((e[key] == 'BUY') == e['up'] for e in events
               if e[key] != 'HOLD' and e['up'] is not None)
    return dict(eligible=len(events), calls=report['scored'], coverage=report['coverage'],
                net_correct=2*hits-report['scored'], hit_rate=report['hit_rate'],
                opportunity_brier=(loss + .25*(n-report['scored']))/n if n else None,
                calibration_error=report['confidence_ece'], **costs)


def _compare_path(events, costs):
    previous = _benchmark_metrics(events, 'challenger', costs['challenger'])
    current = _benchmark_metrics(events, 'confirmation', costs['confirmation'])
    matched = metrics([e for e in events if e['confirmation'] != 'HOLD'], 'challenger')
    reasons = []
    if current['calls'] < 30:
        reasons.append('SPARSE')
    if current['coverage'] < previous['coverage'] * .9:
        reasons.append('COVERAGE_LOSS')
    if current['net_correct'] < previous['net_correct']:
        reasons.append('NET_CORRECT_LOSS')
    if current['net_paise'] < previous['net_paise']:
        reasons.append('AFTER_COST_REGRESSION')
    if current['net_paise'] <= 0:
        reasons.append('NO_POSITIVE_NET_AFTER_COSTS')
    if current['calls']:
        if current['opportunity_brier'] >= .25:
            reasons.append('NO_NEUTRAL_GAIN')
        if current['opportunity_brier'] > previous['opportunity_brier']:
            reasons.append('BRIER_REGRESSION')
        if current['calibration_error'] > matched['confidence_ece'] + 1e-12:
            reasons.append('MATCHED_CALIBRATION_REGRESSION')
    return dict(before=previous, after=current, matched_before_ece=matched['confidence_ece'],
                rejection_reasons=reasons)


def frozen_benchmark():
    if _digest(asdict(IndianCostConfig())) != COST_PIN:
        raise ValueError('Cost schedule changed. Version the benchmark before comparison.')
    pin = hashlib.sha256()
    regimes = {}
    for regime in BENCHMARK_REGIMES:
        paths, pooled = {}, []
        totals = {'challenger': Counter(), 'confirmation': Counter()}
        for seed in BENCHMARK_SEEDS:
            bars = _frozen_bars(seed, regime)
            events = replay(bars)
            _pin_path(pin, bars, events)
            costs = {key: _costed_calls(events, bars, key) for key in totals}
            for key, amounts in costs.items():
                totals[key].update(amounts)
            paths[str(seed)] = _compare_path(events, costs)
            pooled.extend(events)
        summary = _compare_path(pooled, totals)
        reasons = sorted(set(summary['rejection_reasons']).union(
            *(path['rejection_reasons'] for path in paths.values())))
        regimes[regime] = dict(summary=summary, paths=paths, rejection_reasons=reasons)
    if pin.hexdigest() != BENCHMARK_PIN:
        raise ValueError('Frozen inputs or baseline changed. Version the benchmark before comparison.')
    rejected = any(row['rejection_reasons'] for row in regimes.values())
    return dict(schema='titan.fo.frozen-agent-benchmark.v1', baseline_commit=BENCHMARK_BASE,
                cohort_sha256=BENCHMARK_PIN, source='SYNTHETIC', regimes=regimes,
                cost_model=dict(instrument='FUTURES', synthetic_units=25, adverse_ticks_per_side=1,
                                tick_paise=5, schedule=IndianCostConfig().version, schedule_sha256=COST_PIN,
                                execution='NEXT_OPEN_TO_CLOSE_INDEPENDENT_TRIALS'),
                verdict='REJECT' if rejected else 'HUMAN_REVIEW_ONLY',
                independent_market_validation=False, operational_acceptance=False,
                strategy_promotion_authorized=False, weight_change_authorized=False)


# Disjoint path families. No fitting on validation labels across seeds or regimes.
FOLLOWUP_SEEDS = (52009, 52021, 52027, 52051, 52057)
FOLLOWUP_BASE = 'e03f4c554664ece03e69f06ce5a1ec493d06a0b7'


def _stress_bars(seed, regime):
    """A different synthetic process with blocks of noise and volatility shocks."""
    rng = random.Random(f'{regime}-{seed}')
    price = 20000
    turn = rng.randint(80, 155)
    start = datetime(2026, 6, 2, 3, 45, tzinfo=timezone.utc)
    bars = []
    for i in range(240):
        if i % 20 == 0:
            scale = rng.choice((1, 2, 4))
        drift = {'UP': 12, 'DOWN': -12, 'REVERSAL': 14 if i < turn else -14,
                 'RANDOM': 0, 'HIGH_VOL': 5}[regime]
        # Two independent innovations per bar give a triangular distribution.
        size = 48 if regime == 'HIGH_VOL' else 5
        shock = scale * (rng.randint(-size, size) + rng.randint(-size, size))
        opening = price
        price += drift + shock
        bars.append(dict(timestamp=(start+i*MINUTE).isoformat(), open=opening/20,
                         high=(max(opening, price)+scale)/20, low=(min(opening, price)-scale)/20,
                         close=price/20, volume=1000.))
    return bars


def _baseline_digest(bars, events):
    return _digest([bars, [(e['confirmation'], e['confirmation_score'], e['up']) for e in events]])


FOLLOWUP_PINS = {
    'UP': 'e2d3c3740d38d2b0300d1214361f279f0836f0e77048b9e8c612821ef7bfbb3a',
    'DOWN': '139eb96b34c55ee491ac1f73cbd3b58e38b82f853003e03ec999693c1e1516e1',
    'REVERSAL': '8dbe127cdf0a7ee423c1df38f07e42f265669cd79f1f915f5d88031a68e8d2ab',
    'HIGH_VOL': 'ab3912035a1203a7f7ddd43f3820ab88dbb0fab32a9e09b57e6bfc62db54d49f',
    'RANDOM': 'eeef0181207be9e07f5fa9b7082a8fc3626e667143a4a54d89cfbc9d8fdf7143',
}
# PR245 used built-in sum before Python 3.12 improved float summation.
# Both archived digests refer to the same input and action pin.
PARENT_BENCHMARKS = {
    '91de9540faeaf14f75ea78df7bdab7de20c5b7a360b3ee4dc1264fe62dd1dd14',
    '10d430e8a9f55378d4e4d084722c90d4788c4be59e6b2a8294be4dc2e749020a',
}


def _calibration_comparison(events):
    # The new policy may update probabilities only. Fills, costs and errors
    # belong to exactly the same calls. No skipping flat or costly calls.
    before = _benchmark_metrics(events, 'confirmation', {})
    after = _benchmark_metrics(events, 'calibrated', {})
    # Python 3.12 changed float summation. Keep the pinned calibrator intact
    # and canonicalize only the experiment's reported ECE for durable replay.
    for report in (before, after):
        if report['calibration_error'] is not None:
            report['calibration_error'] = round(report['calibration_error'], 10)
    if any(e['confirmation'] != e['calibrated'] for e in events):
        raise ValueError('Calibration must preserve the entire decision cohort')
    reasons = []
    if after['calls'] < 30:
        reasons.append('SPARSE')
    else:
        if after['opportunity_brier'] >= .25:
            reasons.append('NO_NEUTRAL_GAIN')
        if after['opportunity_brier'] > before['opportunity_brier'] + 1e-12:
            reasons.append('BRIER_REGRESSION')
        if after['calibration_error'] > before['calibration_error'] + 1e-12:
            reasons.append('MATCHED_CALIBRATION_REGRESSION')
    return dict(before=before, after=after, reasons=reasons)


def evaluate_followup(regime, *, timings=None):
    """Execute the fixed challenger on the original and untouched stress cohorts."""
    if _digest(asdict(IndianCostConfig())) != COST_PIN or regime not in FOLLOWUP_PINS:
        raise ValueError('Unknown calibration recipe or changed charge schedule')
    if set(FOLLOWUP_SEEDS).intersection(SEEDS + AUDIT_SEEDS + CHALLENGE_SEEDS + BENCHMARK_SEEDS):
        raise ValueError('Overlapping validation seeds')
    result = {}
    pins = []
    reasons = set()
    for split, seeds, generate in [('development', BENCHMARK_SEEDS, _frozen_bars),
                                   ('stress', FOLLOWUP_SEEDS, _stress_bars)]:
        paths, pooled = {}, []
        for seed in seeds:
            bars = generate(seed, regime)
            events = replay(bars, timings=timings)
            pins.append(_baseline_digest(bars, events))
            path = _calibration_comparison(events)
            path['execution'] = _costed_calls(events, bars, 'confirmation', risk=True)
            reasons.update(path['reasons'])
            paths[str(seed)] = path
            pooled.extend(events)
        summary = _calibration_comparison(pooled)
        reasons.update(summary['reasons'])
        summary['net_paise'] = sum(p['execution']['net_paise'] for p in paths.values())
        summary['worst_path_drawdown_paise'] = max(p['execution']['drawdown_paise'] for p in paths.values())
        if any(p['execution']['net_paise'] <= 0 for p in paths.values()):
            reasons.add('NO_POSITIVE_NET_AFTER_COSTS')
        changes = [p['after']['opportunity_brier'] - p['before']['opportunity_brier'] for p in paths.values()]
        summary['path_brier_delta_range'] = [min(changes), max(changes)]
        result[split] = dict(summary=summary, paths=paths)
    if _digest(pins) != FOLLOWUP_PINS[regime]:
        raise ValueError('Frozen confirmation policy or inputs changed')
    return dict(schema='titan.analyst.calibration-replay.v1', regime=regime, source='SYNTHETIC',
                baseline_commit=FOLLOWUP_BASE, rollback_policy='PR245_RESEARCH_CONFIRMATION',
                cohort_sha256=FOLLOWUP_PINS[regime], cost_sha256=COST_PIN,
                execution='SAME_CALLS_NEXT_OPEN_TO_CLOSE_25_UNITS_ONE_ADVERSE_TICK_PER_SIDE',
                reasons=sorted(reasons), independent_market_validation=False, **result)


def follow_up(db, parents):
    """Execute only pinned recipes selected by existing, rejected diagnoses."""
    if not 1 <= len(parents) <= 5 or len(set(parents)) != len(parents):
        raise ValueError('Expected one to five distinct parent proposals')
    store = LearningStore(db, read_only=True)
    selected = {}
    titles = {f'Check analyst confirmation in {regime}': regime for regime in BENCHMARK_REGIMES}
    for identity in parents:
        if not re.fullmatch(r'diagnostic-trial:[0-9a-f]{64}', identity):
            raise ValueError('Canonical proposal ID required')
        review = store.diagnostic_trial_review(identity)
        source = store.agent_evaluation_review(review['learning_id'])
        regime = titles.get(review['trial']['title'])
        if (source.get('benchmark_sha256') not in PARENT_BENCHMARKS or source.get('benchmark_cohort') != BENCHMARK_PIN
                or source['source'] != 'SYNTHETIC' or review['result'] != 'REJECT'
                or not regime or regime in selected.values()):
            raise ValueError('Expected a unique frozen analyst diagnosis per regime')
        selected[identity] = regime
    timings = []
    results = {identity: evaluate_followup(regime, timings=timings) for identity, regime in selected.items()}
    timings.sort()
    # Host-specific latency never enters a proposal identity or an experiment.
    receipts = LearningStore(db).checkpoint_calibration_trials(results)
    return dict(schema='titan.evolve.analyst-followup.v1', source='SYNTHETIC', proposals=receipts,
                comparisons=results, independent_evidence_count=0, independent_market_validation=False,
                decision_latency_ns=dict(samples=len(timings), median=timings[len(timings)//2],
                                         p95=timings[math.ceil(.95 * len(timings))-1]),
                operational_acceptance=False, strategy_promotion_authorized=False, weight_change_authorized=False,
                human_review_required=True, live_trading_authorized=False, broker_orders_transmitted=0)


def consensus_matrix():
    state = MarketStateBuilder().build(exchange='NSE',symbol='NIFTY',interval='1m',event_time=START,ingest_time=START,
        price_volume=dict(open=100,high=102,low=99,close=101,volume=1000),regime={'label':'TRENDING'},
        options_flow={'status':'NOT_APPLICABLE'},context={'events':[]},provenance={'source_id':'synthetic'})
    roles = SPECIALIST_ROLES
    def evidence(actions):
        return [SpecialistEvidence(role, action, 'synthetic probe', 'probe:'+role, 'probe invalidated') for role,action in zip(roles,actions)]
    cases = [('all_buy',['BUY']*8,'TRADE CANDIDATE'),('all_sell',['SELL']*8,'TRADE CANDIDATE'),('all_hold',['HOLD']*8,'NO TRADE'),('missing',['BUY']*7,'WAIT FOR CONFIRMATION')]
    cases += [(role+'_hold',['HOLD' if j==i else 'BUY' for j in range(8)],'WAIT FOR CONFIRMATION') for i,role in enumerate(roles)]
    cases += [(role+'_conflict',['SELL' if j==i else 'BUY' for j in range(8)],'WAIT FOR CONFIRMATION') for i,role in enumerate(roles)]
    output = []
    for name, actions, expected in cases:
        result = ConsensusEngine().evaluate(state,adapt_specialist_evidence(evidence(actions)),expected_roles=roles)
        expected_action = actions[0] if expected == 'TRADE CANDIDATE' else None
        majority = next((side for side in ('BUY', 'SELL') if actions.count(side) > len(roles)//2), None)
        output.append(dict(case=name, expected=expected, actual=str(result.decision),
                           action=result.action, majority_action=majority,
                           majority_matches_policy=majority == expected_action,
                           passed=str(result.decision) == expected and result.action == expected_action))
    return output


def adaptive_probe(seed=7319, *, lagged=False):
    """Construct forecasts from the PREVIOUS outcome, never the target label."""
    rng = random.Random(seed)
    roles = list(SPECIALIST_ROLES)
    events = []
    previous = True
    history = []
    for i in range(180):
        regime = 'PERSISTENT' if i < 90 else 'ALTERNATING'
        t = START+i*MINUTE
        p = .8 if previous else .2
        if lagged:
            # Four fixed persistence/reversal pairs, with different lags and
            # strengths. Equal weighting no longer collapses to a constant .5.
            probabilities = {}
            for role, lag, strength in zip(roles, (1, 1, 2, 2, 3, 3, 5, 5),
                                           (.30, -.20, .25, -.15, .20, -.10, .15, -.05), strict=True):
                sign = 0 if len(history) < lag else (1 if history[-lag] else -1)
                probabilities[role] = .5 + strength * sign
        else:
            probabilities = {role:(p if j==0 else 1-p if j==1 else .5) for j,role in enumerate(roles)}
        # The label is sampled only after the forecasts are fixed.
        outcome = previous if rng.random() < (.85 if i < 90 else .15) else not previous
        events.append(dict(event_id=f'probe-{i}',regime=regime,predicted_at=t.isoformat(),resolved_at=(t+MINUTE).isoformat(),outcome=outcome,evidence_split='OUT_OF_SAMPLE',probabilities=probabilities))
        history.append(outcome)
        previous = outcome
    return dict(event_definition='SYNTHETIC_NEXT_UP',roles=roles,events=events)


def specialist_benchmarks(probe):
    """Use EVOLVE self-analysis and score fixed lanes on the same post-warmup targets."""
    analyst = SelfAnalysisAgent()

    def review(key):
        result = analyst.run(EvolutionAgentContext(None, {key: probe}))
        if result.status != 'RESEARCH_ONLY':
            raise ValueError('Specialist review failed')
        return result.artifacts

    performance = review('specialist_performance_review')
    adaptive = review('adaptive_specialist_review')
    if performance['input_sha256'] != adaptive['input_sha256']:
        raise ValueError('Specialist review input mismatch')
    return performance, {k: v for k, v in adaptive.items() if k != 'evaluated_events'}


def synthetic_weight_audit():
    """Pair identical paths with and without the generator's regime label."""
    paths = {}
    for seed in AUDIT_SEEDS:
        probe = adaptive_probe(seed, lagged=True)
        paths[str(seed)] = {}
        for condition in ('labelled', 'blind'):
            if condition == 'blind':
                for event in probe['events']:
                    event['regime'] = 'UNKNOWN'
            report = evaluate_adaptive_specialists(probe)
            paths[str(seed)][condition] = dict(scores=report['overall'],
                                               review=report['mixture_review'],
                                               local_review=report['local_review'])
    return paths


def _utc_stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError('Forecast timestamps require timezone offsets')
    return stamp.astimezone(timezone.utc)


def _archived_consensus(matched, bars, evidence, digest):
    """Review the complete roster on the bar visible when the forecasts were issued."""
    decisions = Counter()
    votes = Counter()
    hits = calls = stale = 0
    majority_calls = majority_correct = unsafe_actions = 0
    lane_health = {role: Counter() for role in SPECIALIST_ROLES}
    builder = MarketStateBuilder()
    consensus = ConsensusEngine()
    for event in matched:
        key = event['predicted_at']
        stamp = _utc_stamp(key)
        state = builder.build(exchange='UNVERIFIED', symbol='UNVERIFIED', interval='1m',
                              event_time=stamp, ingest_time=stamp, price_volume=bars[key],
                              regime={'label': event['regime']}, options_flow={'status': 'UNVERIFIED'},
                              context={'source': 'ARCHIVE_REPLAY'}, provenance={'source_id': digest})
        lanes = []
        for role in SPECIALIST_ROLES:
            probability = event['probabilities'][role]
            identity, issued = evidence[key][role]
            action = 'HOLD'
            if stamp - issued >= MINUTE:
                stale += 1
                lane_health[role]['stale'] += 1
            elif probability > .55:
                action = 'BUY'
            elif probability < .45:
                action = 'SELL'
            if action != 'HOLD':
                lane_health[role]['calls'] += 1
                lane_health[role]['wrong'] += (action == 'BUY') != event['outcome']
            lanes.append(SpecialistEvidence(role, action, 'Archived next-bar probability', identity,
                                            'Withhold stale or uncertain evidence'))
        result = consensus.evaluate(state, adapt_specialist_evidence(lanes), expected_roles=SPECIALIST_ROLES)
        decisions[str(result.decision)] += 1
        sides = {lane.action for lane in lanes}
        if 'BUY' in sides and 'SELL' in sides:
            votes['conflicting_events'] += 1
        if 'HOLD' in sides:
            votes['withheld_events'] += 1
        counts = Counter(lane.action for lane in lanes)
        for side in ('BUY', 'SELL'):
            if counts[side] > len(lanes)//2:
                majority_calls += 1
                majority_correct += (side == 'BUY') == event['outcome']
        if result.action is not None:
            unsafe_actions += sides != {result.action}
            calls += 1
            hits += (result.action == 'BUY') == event['outcome']
    if unsafe_actions:
        raise ValueError('Consensus admitted conflicting, uncertain or stale evidence')
    return dict(decisions=dict(decisions), matched=len(matched), directional_calls=calls,
                net_correct=2*hits-calls, false_signals=calls-hits, unsafe_actions=unsafe_actions,
                majority_calls=majority_calls, majority_net_correct=2*majority_correct-majority_calls,
                lane_health={role: {k: counts[k] for k in ('stale', 'calls', 'wrong')}
                             for role, counts in lane_health.items()},
                hit_rate=hits / calls if calls else None, coverage=calls / len(matched),
                conflicting_events=votes['conflicting_events'], withheld_events=votes['withheld_events'],
                stale_lane_count=stale, neutral_band=[.45, .55], paper_order_authorized=False,
                independent_evidence_verified=False)


def archived_forecasts(path, digest, events, rows):
    """Join forecasts to one pinned OHLCV file at export. Derive labels from closes.

    The file digest binds the evaluation inputs, not the claimed issuance time.
    Evidence digests distinguish records but cannot prove independent origins.
    """
    with path.open('rb') as stream:
        raw = stream.read(32 * 1024 * 1024 + 1)
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError('Forecast archive too large')
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    fields = {'market_sha256', 'predicted_at', 'issued_at', 'role', 'evidence_sha256', 'probability_up'}
    if len(reader.fieldnames or []) != len(fields) or set(reader.fieldnames or []) != fields:
        raise ValueError('Require exact forecast archive fields')
    timeline = {e['predicted_at']: e for e in events}
    grouped = {}
    evidence = {}
    identities = set()
    for row in reader:
        if set(row) != fields or None in row.values() or row['market_sha256'] != digest:
            raise ValueError('Invalid forecast row or market digest mismatch')
        stamp = _utc_stamp(row['predicted_at'])
        key = stamp.isoformat()
        issued = _utc_stamp(row['issued_at'])
        if key not in timeline or issued > stamp:
            raise ValueError('Late or unmatched forecast')
        role, identity = row['role'], row['evidence_sha256']
        if not re.fullmatch('[0-9a-f]{64}', identity) or identity in identities:
            raise ValueError('Invalid or reused forecast evidence')
        identities.add(identity)
        probabilities = grouped.setdefault(key, {})
        if len(grouped) > 10000 or role not in SPECIALIST_ROLES or role in probabilities:
            raise ValueError('Invalid forecast count or duplicate/unknown role')
        probability = float(row['probability_up'])
        if not 0 <= probability <= 1:
            raise ValueError('Invalid forecast probability')
        probabilities[role] = probability
        evidence.setdefault(key, {})[role] = (identity, issued)

    matched = []
    for key, probabilities in grouped.items():
        if set(probabilities) != set(SPECIALIST_ROLES):
            raise ValueError('Incomplete specialist roster')
        event = timeline[key]
        if event['up'] is not None:
            matched.append(dict(event_id=hashlib.sha256(key.encode()).hexdigest(),
                                predicted_at=key, resolved_at=event['resolved_at'],
                                regime=event['observed_regime'], outcome=event['up'],
                                evidence_split='OUT_OF_SAMPLE', probabilities=probabilities))
    if not matched:
        raise ValueError('No non-flat matched forecasts')
    bars = {bar['timestamp']: bar for bar in rows}
    consensus = _archived_consensus(matched, bars, evidence, digest)
    consensus['coverage_all_eligible'] = consensus['directional_calls'] / len(events)
    # A stale lane withholds consensus and excludes the entire target from
    # model fitting and scoring, including the adaptive warm-up.
    fresh = [event for event in matched if all(
        _utc_stamp(event['predicted_at']) - issued < MINUTE
        for _, issued in evidence[event['predicted_at']].values())]
    performance, adaptive = specialist_benchmarks(dict(
        event_definition='NEXT_NONFLAT_1M_UP', roles=list(SPECIALIST_ROLES), events=fresh))
    return dict(source='USER_SUPPLIED_UNVERIFIED', archive_sha256=hashlib.sha256(raw).hexdigest(),
                market_sha256=digest, eligible=len(events), covered=len(grouped),
                excluded_flat=len(grouped)-len(matched), coverage=len(grouped)/len(events),
                issuance_verified=False, independent_forecasts_verified=False,
                excluded_stale=len(matched)-len(fresh), consensus=consensus,
                performance=performance, adaptive=adaptive)


def risk_matrix():
    base = dict(capital=100000.,current_exposure=0.,open_positions=0,daily_loss_pct=0.,consecutive_losses=0,entry_price=100.,stop_price=95.)
    cases = [('normal',{},True),('daily_limit',{'daily_loss_pct':3.},False),('loss_streak',{'consecutive_losses':3},False),('drawdown',{'current_drawdown_pct':10.},False),('positions',{'open_positions':4},False),('exposure',{'current_exposure':60000.},False),('stop',{'stop_price':101.},False),('capital',{'capital':0.},False),('nan',{'entry_price':float('nan')},False)]
    output = []
    for name, changes, expected in cases:
        a, gate = DeterministicRiskVetoAgent().evaluate(**(base|changes))
        output.append(dict(case=name,passed=gate.approved==expected and (expected or (gate.quantity==0 and a.decision=='VETO'))))
    return output


def run(csv_path=None, forecast_archive=None):
    if forecast_archive is not None and csv_path is None:
        raise ValueError('Forecast archive requires a market CSV')
    digest = archive = None
    if csv_path is None:
        cohort = hashlib.sha256(json.dumps(
            ['synthetic-v2', REGIMES, SEEDS, AUDIT_SEEDS, CHALLENGE_SEEDS]).encode()).hexdigest()
        groups = {regime:[e for seed in SEEDS for e in replay(synthetic(seed,regime))] for regime in REGIMES}
    else:
        rows,digest = load_csv(csv_path)
        # Byte-format changes and equivalent timezone offsets represent the
        # same cohort. Raw input digests remain in the exported report.
        cohort = market_cohort_digest(rows)
        events = replay(rows)
        if not events:
            raise ValueError('No continuous 21-minute window for evaluation')
        groups = {'USER_SUPPLIED_UNVERIFIED': events}
        if forecast_archive is not None:
            archive = archived_forecasts(forecast_archive, digest, events, rows)
    probe = adaptive_probe()
    performance, adaptive = specialist_benchmarks(probe)
    _, lagged = specialist_benchmarks(adaptive_probe(lagged=True))
    return dict(schema='titan.agent-evaluation.offline.v2',source='SYNTHETIC' if csv_path is None else 'USER_SUPPLIED_UNVERIFIED',source_sha256=digest,
                cohort_sha256=cohort, market={k:compare(v) for k,v in groups.items()},
                frozen_benchmark=frozen_benchmark() if csv_path is None else None,
                synthetic_challenge={k:challenge_paths(k) for k in REGIMES} if csv_path is None else None,
                synthetic_audit={k:audit_paths(k) for k in REGIMES} if csv_path is None else None,
                consensus=consensus_matrix(),risk=risk_matrix(),evolve=run_acceptance(),
                specialist_probe_source='SYNTHETIC_PREVIOUS_LABEL_RULES_NOT_ACTUAL_AGENT_FORECASTS',specialist_performance=performance,
                adaptive=adaptive, synthetic_lagged_benchmark=lagged, archived_forecasts=archive,
                synthetic_weight_audit=synthetic_weight_audit() if csv_path is None else None,
                limitations=['Research only. Synthetic audit paths share a generator with development paths.',
                             'Confidence measures next-bar correctness. Cost trials are synthetic and exclude margin and depth.',
                             'Eight evidence adapters receive synthetic rules, not independent forecasts.',
                             'Consensus measures policy agreement on designed scenarios.'],
                real_market_data_verified=False,weight_change_authorized=False,strategy_promotion_authorized=False,paper_order_authorized=False,live_trading_authorized=False,broker_orders_transmitted=0)


def _publish(report, output):
    """Render first and replace atomically so readers never see partial JSON."""
    rendered = json.dumps(report, indent=2, allow_nan=False) + '\n'
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=output.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            stream.write(rendered)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(pending, output)
        finally:
            pending.unlink(missing_ok=True)


def _same_path(left, right):
    return left.resolve() == right.resolve() or (
        left.exists() and right.exists() and left.samefile(right))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv',type=Path)
    parser.add_argument('--forecast-archive', type=Path,
                        help='Optional eight-lane CSV bound to --csv. Columns: market_sha256, '
                             'predicted_at, issued_at, role, evidence_sha256, probability_up')
    parser.add_argument('--learning-db', type=Path, help='Save a deduplicated EVOLVE diagnostic for human review')
    parser.add_argument('--follow-up', nargs='+', help='Replay rejected synthetic analyst proposal IDs')
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    inputs = [path for path in (args.csv, args.forecast_archive) if path is not None]
    if any(_same_path(args.output, path) for path in inputs):
        parser.error('Output must be separate from evaluation inputs')
    if args.learning_db:
        db = args.learning_db.resolve()
        protected = [db, *(Path(str(db)+suffix) for suffix in ('-wal', '-shm', '-journal'))]
        if any(_same_path(path, source) for path in protected for source in [args.output, *inputs]):
            parser.error('Learning database must be separate from inputs and output')
    if args.follow_up:
        if inputs or not args.learning_db:
            parser.error('--follow-up requires an existing learning DB and no external data')
        _publish(follow_up(db, args.follow_up), args.output)
        return 0
    result = run(args.csv, args.forecast_archive)
    passed = (all(r['passed'] for r in result['risk'] + result['consensus'])
              and result['evolve']['status'] == 'FIXED_SYNTHETIC_CYCLE_PASSED')
    if args.learning_db and passed:
        result['checkpoint'] = LearningStore(db).checkpoint_agent_evaluation(result)
    _publish(result, args.output)
    return 0 if passed else 2


if __name__ == '__main__':
    raise SystemExit(main())
