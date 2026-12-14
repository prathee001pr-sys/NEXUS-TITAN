from copy import deepcopy
from datetime import datetime,timedelta,timezone
import pytest
from scripts.run_agent_cost_review import cost_guard_review


def fixture(pattern):
    bars,events=[],[]
    start=datetime(2025,1,1,4,tzinfo=timezone.utc)
    for day,change in enumerate(pattern):
        for i in range(21):
            t=start+timedelta(days=day,minutes=i)
            bars.append(dict(timestamp=t.isoformat(),open=100.,close=100.+change))
            if i:
                events.append(dict(predicted_at=(t-timedelta(minutes=1)).isoformat(),resolved_at=t.isoformat(),confirmation='BUY'))
    return bars,events


def test_stable_path_must_beat_original_and_cash():
    bars,events=fixture([.2]*26)
    r=cost_guard_review(bars,events,source='SYNTHETIC')
    assert r['evaluated_sessions']==21
    assert r['summary']['10']['candidate_calls']==420
    assert r['summary']['10']['candidate_net_bps']==r['summary']['10']['original_net_bps']
    assert r['verdict']=='REJECT_OR_MORE_EVIDENCE'
    assert not r['strategy_promotion_authorized']


def test_regime_change_retains_first_loss_without_lookahead():
    bars,events=fixture([.2]*10+[-.2]*16)
    r=cost_guard_review(bars,events,source='SYNTHETIC')
    assert r['evaluated'][5]['retain_calls'] is True
    assert r['evaluated'][5]['candidate']['10']['net_bps']<0
    assert r['evaluated'][6]['retain_calls'] is False
    assert r['summary']['10']['opportunities']==420
    assert r['summary']['10']['candidate_calls']==120
    assert r['summary']['10']['candidate_net_bps']>r['summary']['10']['original_net_bps']
    assert r['summary']['10']['negative_candidate_sessions']==1


def test_mutating_future_cannot_change_current_policy():
    b,e=fixture([.2]*12)
    a=cost_guard_review(b,e,source='SYNTHETIC')
    b2,e2=fixture([.2]*8+[-.2]*4)
    z=cost_guard_review(b2,e2,source='SYNTHETIC')
    assert a['evaluated'][:3]==z['evaluated'][:3]
    assert a['evaluated'][3]['retain_calls']==z['evaluated'][3]['retain_calls']


def test_cash_and_sparse_sessions_not_hidden():
    b,e=fixture([.2]*8)
    for row in e[100:120]:row['confirmation']='HOLD'
    r=cost_guard_review(b,e,source='USER_SUPPLIED_UNVERIFIED')
    assert r['summary']['10']['opportunities']==60
    assert r['evaluated'][0]['original']['10']['calls']==0
    assert r['evaluated'][1]['retain_calls'] is False
    assert 'INSUFFICIENT_EVALUATED_SESSIONS' in r['reasons']


@pytest.mark.parametrize('case',['duplicate','missing','nonfinite','action','naive','badsource','empty','reverse'])
def test_malformed_input(case):
    b,e=fixture([.2]*6)
    source='SYNTHETIC'
    if case=='duplicate':e[1]=deepcopy(e[0])
    elif case=='missing':e[0]['resolved_at']=(datetime.fromisoformat(e[0]['resolved_at'])+timedelta(days=30)).isoformat()
    elif case=='nonfinite':b[1]['open']=float('nan')
    elif case=='action':e[0]['confirmation']='VETO'
    elif case=='naive':b[0]['timestamp']=b[0]['timestamp'][:19]
    elif case=='badsource':source='AUTHENTICATED'
    elif case=='empty':e=[]
    elif case=='reverse':b.reverse()
    with pytest.raises(ValueError):cost_guard_review(b,e,source=source)
