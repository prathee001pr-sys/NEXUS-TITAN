"""Offline, read-only agent evaluation. No training, promotion or order authority."""
from __future__ import annotations
import argparse, csv, hashlib, io, json, math, random, sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
from nexus_titan.ai_agents.agent_system import MarketAnalystAgent, DeterministicRiskVetoAgent
from nexus_titan.intelligence.specialist_roles import SPECIALIST_ROLES
sys.path.insert(0, str(ROOT))
from scripts.run_evolve_specialist_acceptance import run_acceptance

MAX_ROWS=100_000
MAX_BYTES=32*1024*1024

def synthetic_sessions():
    rng=random.Random(6281)
    start=datetime(2025,1,1,3,45,tzinfo=timezone.utc)
    for regime in ('UP_TREND','DOWN_TREND','RANGE','REVERSAL','HIGH_VOL','RANDOM_WALK'):
        rows=[]; price=1000.0
        for i in range(240):
            prev=price
            step={'UP_TREND':0.7,'DOWN_TREND':-0.7,'RANGE':(1 if i%2 else -1)*1.2,
                  'REVERSAL':0.8 if i<120 else -0.8,'HIGH_VOL':0.4,'RANDOM_WALK':0}[regime]
            price+=step+rng.uniform(-8 if regime=='HIGH_VOL' else -.55,8 if regime=='HIGH_VOL' else .55)
            rows.append({'timestamp':(start+timedelta(minutes=i)).isoformat(),'open':prev,'close':price,
                         'high':max(prev,price)+.25,'low':min(prev,price)-.25,'volume':1000.0})
        yield regime,rows
        start+=timedelta(days=1)

def read_csv(path):
    with path.open('rb') as handle:
        raw=handle.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES: raise ValueError('CSV exceeds size bound')
    reader=csv.DictReader(io.StringIO(raw.decode('utf-8-sig'),newline=''))
    cols={'timestamp','open','high','low','close','volume'}
    if reader.fieldnames is None or len(reader.fieldnames)!=len(cols) or set(reader.fieldnames)!=cols:
        raise ValueError('Require exact OHLCV columns and timestamp')
    rows=[]; prev=None
    for item in reader:
        if len(rows)>=MAX_ROWS or set(item)!=cols or any(v is None for v in item.values()): raise ValueError('Invalid or excessive CSV rows')
        stamp=datetime.fromisoformat(item['timestamp'])
        if stamp.utcoffset() is None: raise ValueError('Timezone-aware timestamps required')
        stamp=stamp.astimezone(timezone.utc)
        if prev is not None and stamp<=prev: raise ValueError('Timestamps must be strictly increasing')
        prev=stamp
        row={k:float(item[k]) for k in cols-{'timestamp'}}
        if not all(math.isfinite(v) for v in row.values()) or not 0<row['low']<=min(row['open'],row['close'])<=max(row['open'],row['close'])<=row['high'] or row['volume']<0:
            raise ValueError('Invalid OHLCV')
        rows.append(row|{'timestamp':stamp.isoformat()})
    if len(rows)<21: raise ValueError('At least 21 bars required')
    return rows,hashlib.sha256(raw).hexdigest()

def replay(rows):
    """Predict using 20 completed bars; score subsequent close only. Reset on gaps."""
    a=MarketAnalystAgent(); decisions=Counter(); hits=0; errors=[]; baseline_hits=0; ties=0
    contiguous=[]; prev=None; eligible=0; matched=[]
    for bar in rows:
        now=datetime.fromisoformat(bar['timestamp'])
        if prev is not None and now-prev!=timedelta(minutes=1): contiguous=[]
        if len(contiguous)==20:
            result=a.analyze(contiguous)
            eligible+=1; decisions[result.decision]+=1
            delta=bar['close']-contiguous[-1]['close']
            if delta==0: ties+=1
            elif result.decision in ('BUY','SELL'):
                up=delta>0
                hit=(result.decision=='BUY')==up
                hits+=hit
                # Existing rule confidence is NOT a calibrated probability.
                p=result.confidence if result.decision=='BUY' else 1-result.confidence
                errors.append((p-int(up))**2)
                last_move=contiguous[-1]['close']-contiguous[-2]['close']
                baseline_hits+=0.5 if last_move==0 else (last_move>0)==up
                matched.append({'predicted_at':contiguous[-1]['timestamp'],'resolved_at':bar['timestamp'],'decision':result.decision,'rule_score':result.confidence,'up':up})
        contiguous=(contiguous+[bar])[-20:];prev=now
    n=len(errors)
    return {'eligible':eligible,'decisions':dict(decisions),'flat_labels':ties,'scored_directional':n,
            'coverage':(decisions['BUY']+decisions['SELL'])/eligible if eligible else None,
            'directional_hit_rate':hits/n if n else None,'matched_last_move_hit_rate':baseline_hits/n if n else None,
            'rule_score_brier':math.fsum(errors)/n if n else None,'neutral_brier':.25 if n else None,
            'status':'DESCRIPTIVE_REVIEW' if n>=30 else 'INSUFFICIENT_DIRECTIONAL_EVIDENCE',
            'review_flags':([flag for flag,condition in (('RULE_SCORE_WORSE_THAN_NEUTRAL', math.fsum(errors)/n>.25),('HIT_RATE_BELOW_LAST_MOVE',hits<baseline_hits)) if condition] if n else ['NO_DIRECTIONAL_EVIDENCE']), 'events':matched}

def risk_matrix():
    base=dict(capital=100000.,current_exposure=0.,open_positions=0,daily_loss_pct=0.,consecutive_losses=0,entry_price=100.,stop_price=95.)
    cases=[('normal',{},True),('daily_limit',{'daily_loss_pct':3.0},False),('loss_streak',{'consecutive_losses':3},False),('drawdown_limit',{'current_drawdown_pct':10.},False),('position_limit',{'open_positions':4},False),('exposure_limit',{'current_exposure':60000.},False),('invalid_stop',{'stop_price':101.},False),('invalid_capital',{'capital':0.},False),('nonfinite_price',{'entry_price':float('nan')},False)]
    a=DeterministicRiskVetoAgent(); result=[]
    for name,change,expected in cases:
        decision,gate=a.evaluate(**(base|change))
        result.append({'case':name,'expected_approved':expected,'actual_approved':gate.approved,'passed':gate.approved==expected and (expected or gate.quantity==0 and decision.decision=='VETO'),'reason':gate.reason})
    return result

def run(csv_path=None):
    digest=None
    if csv_path is None: data=list(synthetic_sessions())
    else:
        rows,digest=read_csv(csv_path)
        data=[('USER_SUPPLIED_UNVERIFIED',rows)]
    report={'schema':'titan.agent-evaluation.offline.v1','source_type':'SYNTHETIC' if csv_path is None else 'USER_SUPPLIED_UNVERIFIED',
            'source_sha256':digest,
            'market_analyst':{k:replay(v) for k,v in data},'risk_veto':risk_matrix(), 'evolve':run_acceptance(),
            'specialist_lanes':{'roles':list(SPECIALIST_ROLES),'status':'NO_AUTHENTIC_MATCHED_FORECASTS','note':'Evidence adapters, not independent forecast generators.'},
            'limitations':['Rule-score Brier is descriptive, not calibrated probability.', 'Last-move benchmark scores a flat previous move as half a hit.','No fees, fill model or P&L; not market validation.','CSV source is not authenticated; one instrument and one-minute bars only.','No promotion or trading authority.'],
            'real_market_data_verified':False,'strategy_promotion_authorized':False,'weight_change_authorized':False,'paper_order_authorized':False,'live_trading_authorized':False,'broker_orders_transmitted':0}
    return report

def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--csv',type=Path);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    report=run(args.csv);args.output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    return 0 if all(r['passed'] for r in report['risk_veto']) and report['evolve']['status']=='FIXED_SYNTHETIC_CYCLE_PASSED' else 2
if __name__=='__main__': raise SystemExit(main())
