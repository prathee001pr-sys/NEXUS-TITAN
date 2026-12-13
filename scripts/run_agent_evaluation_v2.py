"""Bounded offline evaluation; synthetic evidence is never market acceptance."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import random
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from nexus_titan.ai_agents.agent_system import MarketAnalystAgent, DeterministicRiskVetoAgent
from nexus_titan.intelligence import MarketStateBuilder, ConsensusEngine
from nexus_titan.intelligence.specialist_roles import SPECIALIST_ROLES, SpecialistEvidence, adapt_specialist_evidence
from nexus_titan.intelligence.adaptive_specialists import evaluate_adaptive_specialists
from nexus_titan.intelligence.specialist_performance import evaluate_specialist_performance
from scripts.run_evolve_specialist_acceptance import run_acceptance

REGIMES = ('UP', 'DOWN', 'RANGE', 'REVERSAL', 'HIGH_VOL', 'RANDOM')
SEEDS = (6281, 7319, 9041)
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


def replay(rows):
    """Fixed candidate: abstain on weak trend, reversal conflict or high ATR.

    No fitting or runtime mutation. Score candidates on their own coverage AND
    the shared cohort; compare rule scores to neutral, not calibrated odds.
    """
    agent = MarketAnalystAgent()
    history, events = [], []
    last = None
    for bar in rows:
        t = datetime.fromisoformat(bar['timestamp'])
        if last is not None and t-last != MINUTE:
            history = []
        if len(history) == 20:
            a = agent.analyze(history)
            recent = history[-1]['close']-history[-6]['close']
            direction = a.decision
            candidate = direction
            if direction in ('BUY','SELL') and ((a.directional_efficiency or 0) < .45 or (a.atr_percent or 0) >= 1.0 or recent == 0 or (recent > 0) != (direction == 'BUY')):
                candidate = 'HOLD'
            delta = bar['close']-history[-1]['close']
            previous = history[-1]['close']-history[-2]['close']
            events.append(dict(predicted_at=history[-1]['timestamp'],resolved_at=bar['timestamp'],
                               baseline=direction,candidate=candidate,score=a.confidence,
                               up=None if delta == 0 else delta > 0,
                               last_move=None if previous == 0 else previous > 0))
        history = (history+[bar])[-20:]
        last = t
    return events


def metrics(events, key):
    active = [e for e in events if e[key] in ('BUY','SELL')]
    scored = [e for e in active if e['up'] is not None]
    n = len(scored)
    hits = sum((e[key]=='BUY') == e['up'] for e in scored)
    baseline = sum(.5 if e['last_move'] is None else e['last_move']==e['up'] for e in scored)
    loss = math.fsum(((e['score'] if e[key]=='BUY' else 1-e['score'])-int(e['up']))**2 for e in scored)
    return dict(eligible=len(events), decisions=dict(Counter(e[key] for e in events)), scored=n,
                flat_active=len(active)-n, coverage=len(active)/len(events) if events else None,
                hit_rate=hits/n if n else None, matched_last_move=baseline/n if n else None,
                rule_score_brier=loss/n if n else None, neutral_brier=.25 if n else None,
                net_correct_per_opportunity=(2*hits-n)/len(events) if events else None,
                review='DESCRIPTIVE_ONLY' if n >= 30 else 'INSUFFICIENT_EVIDENCE')


def compare(events):
    shared = [e for e in events if e['candidate'] in ('BUY','SELL')]
    return dict(original=metrics(events,'baseline'), candidate=metrics(events,'candidate'),
                shared_original=metrics(shared,'baseline'), shared_candidate=metrics(shared,'candidate'))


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
        output.append(dict(case=name,expected=expected,actual=str(result.decision),passed=str(result.decision)==expected))
    return output


def adaptive_probe(seed=7319):
    """Construct forecasts from the PREVIOUS outcome, never the target label."""
    rng = random.Random(seed)
    roles = list(SPECIALIST_ROLES)
    events = []
    previous = True
    for i in range(180):
        regime = 'PERSISTENT' if i < 90 else 'ALTERNATING'
        t = START+i*MINUTE
        p = .8 if previous else .2
        probabilities = {role:(p if j==0 else 1-p if j==1 else .5) for j,role in enumerate(roles)}
        # The label is sampled only after the forecasts are fixed.
        outcome = previous if rng.random() < (.85 if i < 90 else .15) else not previous
        events.append(dict(event_id=f'probe-{i}',regime=regime,predicted_at=t.isoformat(),resolved_at=(t+MINUTE).isoformat(),outcome=outcome,evidence_split='OUT_OF_SAMPLE',probabilities=probabilities))
        previous = outcome
    return dict(event_definition='SYNTHETIC_NEXT_UP',roles=roles,events=events)


def risk_matrix():
    base = dict(capital=100000.,current_exposure=0.,open_positions=0,daily_loss_pct=0.,consecutive_losses=0,entry_price=100.,stop_price=95.)
    cases = [('normal',{},True),('daily_limit',{'daily_loss_pct':3.},False),('loss_streak',{'consecutive_losses':3},False),('drawdown',{'current_drawdown_pct':10.},False),('positions',{'open_positions':4},False),('exposure',{'current_exposure':60000.},False),('stop',{'stop_price':101.},False),('capital',{'capital':0.},False),('nan',{'entry_price':float('nan')},False)]
    output = []
    for name, changes, expected in cases:
        a, gate = DeterministicRiskVetoAgent().evaluate(**(base|changes))
        output.append(dict(case=name,passed=gate.approved==expected and (expected or (gate.quantity==0 and a.decision=='VETO'))))
    return output


def run(csv_path=None):
    digest = None
    if csv_path is None:
        groups = {regime:[e for seed in SEEDS for e in replay(synthetic(seed,regime))] for regime in REGIMES}
    else:
        rows,digest = load_csv(csv_path)
        groups = {'USER_SUPPLIED_UNVERIFIED':replay(rows)}
    probe = adaptive_probe()
    adaptive = evaluate_adaptive_specialists(probe)
    return dict(schema='titan.agent-evaluation.offline.v2',source='SYNTHETIC' if csv_path is None else 'USER_SUPPLIED_UNVERIFIED',source_sha256=digest,
                market={k:compare(v) for k,v in groups.items()},consensus=consensus_matrix(),risk=risk_matrix(),evolve=run_acceptance(),
                specialist_probe_source='SYNTHETIC_PREVIOUS_LABEL_RULES_NOT_ACTUAL_AGENT_FORECASTS',specialist_performance=evaluate_specialist_performance(probe),
                adaptive={k:v for k,v in adaptive.items() if k!='evaluated_events'},
                limitations=['Candidate abstention is research-only and not independently validated.','No P&L or calibration claim; no authenticated market data.','Eight lanes are adapters; synthetic probabilities are test inputs.'],
                real_market_data_verified=False,weight_change_authorized=False,strategy_promotion_authorized=False,paper_order_authorized=False,live_trading_authorized=False,broker_orders_transmitted=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    result = run(args.csv)
    args.output.write_text(json.dumps(result,indent=2,allow_nan=False)+'\n')
    return 0 if all(r['passed'] for r in result['risk']+result['consensus']) and result['evolve']['status']=='FIXED_SYNTHETIC_CYCLE_PASSED' else 2


if __name__ == '__main__':
    raise SystemExit(main())
