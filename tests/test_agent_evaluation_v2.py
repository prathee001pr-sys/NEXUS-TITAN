import csv
from datetime import datetime, timedelta
from copy import deepcopy
import json
import pytest
from scripts.run_agent_evaluation_v2 import (synthetic, replay, compare, metrics, consensus_matrix,
    adaptive_probe, load_csv, run, SEEDS, REGIMES)
from nexus_titan.intelligence.adaptive_specialists import evaluate_adaptive_specialists


@pytest.mark.parametrize('regime', REGIMES)
def test_fixed_candidate_causal_and_matched(regime):
    rows = synthetic(SEEDS[0],regime)
    events = replay(rows)
    assert len(events)==220
    assert replay(rows[:100])==events[:80]
    assert all(e['candidate'] in (e['baseline'],'HOLD') for e in events)
    report = compare(events)
    assert report['candidate']['coverage'] <= report['original']['coverage']
    assert report['shared_original']==report['shared_candidate']


def test_gap_and_flat_metrics():
    rows = synthetic(SEEDS[0],'UP')[:42]
    for row in rows[21:]:
        row['timestamp']=(datetime.fromisoformat(row['timestamp'])+timedelta(hours=1)).isoformat()
    assert len(replay(rows))==2
    assert metrics([], 'baseline')['hit_rate'] is None


def test_every_lane_can_withhold_consensus():
    cases=consensus_matrix()
    assert len(cases)==20 and all(c['passed'] for c in cases)
    assert sum(c['actual']=='TRADE CANDIDATE' for c in cases)==2


def test_adaptive_causal_regime_probe():
    plan=adaptive_probe()
    rows=evaluate_adaptive_specialists(plan)['evaluated_events']
    assert len(rows)==150
    assert all(sum(r['weights'].values())==pytest.approx(1) for r in rows)
    assert all(r['history_last_resolved_at']<=r['predicted_at'] for r in rows)
    changed=deepcopy(plan)
    changed['events'][90]['outcome']=not changed['events'][90]['outcome']
    altered=evaluate_adaptive_specialists(changed)['evaluated_events']
    assert altered[:60]==rows[:60]
    assert altered[60]['weights']==rows[60]['weights']
    assert altered[60]['adaptive_probability']==rows[60]['adaptive_probability']


@pytest.mark.parametrize('invalid',[None,'duplicate','nan','high','short','naive','negative_volume','extra_field'])
def test_csv_boundaries(tmp_path,invalid):
    rows=synthetic(SEEDS[0],'UP')[:30]
    if invalid=='duplicate': rows[1]['timestamp']=rows[0]['timestamp']
    if invalid=='nan': rows[0]['close']=float('nan')
    if invalid=='high': rows[0]['high']=1
    if invalid=='short': rows=rows[:20]
    if invalid=='naive': rows[0]['timestamp']=rows[0]['timestamp'][:19]
    if invalid=='negative_volume': rows[0]['volume']=-1
    if invalid=='extra_field':
        for row in rows: row['extra']='bad'
    path=tmp_path/'input.csv'
    with path.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
    if invalid is None:
        result,digest=load_csv(path)
        assert result==rows and len(digest)==64
    else:
        with pytest.raises(ValueError):load_csv(path)


def test_complete_report_is_offline():
    r=run()
    assert sum(g['original']['eligible'] for g in r['market'].values())==3960
    assert len(r['risk'])==9 and all(c['passed'] for c in r['risk'])
    assert r['evolve']['status']=='FIXED_SYNTHETIC_CYCLE_PASSED'
    assert r['evolve']['observed_specialists']==12
    assert r['specialist_performance']['matched_events']==180
    assert r['adaptive']['overall']['samples']==150
    assert not any(r[k] for k in ('real_market_data_verified','weight_change_authorized','strategy_promotion_authorized','paper_order_authorized','live_trading_authorized','broker_orders_transmitted'))
    json.dumps(r,allow_nan=False)
