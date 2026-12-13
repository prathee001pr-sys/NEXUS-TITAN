from copy import deepcopy
from datetime import datetime,timedelta
import csv
import json
import pytest
from scripts.run_agent_evaluation_v1 import read_csv, replay, synthetic_sessions, risk_matrix, run


def write_csv(path,rows):
    with path.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['timestamp','open','high','low','close','volume']);writer.writeheader();writer.writerows(rows)


def test_synthetic_regime_and_scope():
    r=run()
    assert r['source_type']=='SYNTHETIC' and len(r['market_analyst'])==6
    assert sum(x['eligible'] for x in r['market_analyst'].values())==1320
    assert r['market_analyst']['RANGE']['decisions']=={'HOLD':220}
    assert r['market_analyst']['RANGE']['directional_hit_rate'] is None
    assert r['evolve']['observed_specialists']==12 and r['evolve']['status']=='FIXED_SYNTHETIC_CYCLE_PASSED'
    assert len(r['specialist_lanes']['roles'])==8
    assert not any(r[k] for k in ('real_market_data_verified','strategy_promotion_authorized','weight_change_authorized','paper_order_authorized','live_trading_authorized','broker_orders_transmitted'))
    json.dumps(r,allow_nan=False)


def test_risk_cases():
    rows=risk_matrix();assert len(rows)==9 and all(r['passed'] for r in rows)


def test_causal_prefix():
    rows=next(synthetic_sessions())[1]; r=replay(rows[:100]); assert r['events']==replay(rows)['events'][:len(r['events'])]
    modified=deepcopy(rows); modified[100]['close']+=1
    assert replay(modified)['events'][:len(r['events'])]==r['events']


def test_gap_reset():
    rows=next(synthetic_sessions())[1][:42];rows=rows[:21]+[r|{'timestamp':(datetime.fromisoformat(r['timestamp'])+timedelta(hours=1)).isoformat()} for r in rows[21:]]
    assert replay(rows)['eligible']==2


def test_csv_digest_and_unverified(tmp_path):
    p=tmp_path/'rows.csv'; rows=next(synthetic_sessions())[1];write_csv(p,rows)
    data,digest=read_csv(p);r=run(p)
    assert len(data)==240 and r['source_sha256']==digest and r['source_type']=='USER_SUPPLIED_UNVERIFIED'
    assert not r['real_market_data_verified']

@pytest.mark.parametrize('case',['duplicate','naive','nan','bad_price','bad_volume','reverse','short'])
def test_bad_csv(tmp_path,case):
    rows=next(synthetic_sessions())[1][:30];p=tmp_path/'rows.csv'
    if case=='duplicate':rows[1]['timestamp']=rows[0]['timestamp']
    elif case=='naive':rows[0]['timestamp']=rows[0]['timestamp'][:19]
    elif case=='nan':rows[0]['close']=float('nan')
    elif case=='bad_price':rows[0]['high']=1
    elif case=='bad_volume':rows[0]['volume']=-1
    elif case=='reverse':rows.reverse()
    else:rows=rows[:20]
    write_csv(p,rows)
    with pytest.raises(ValueError):read_csv(p)
