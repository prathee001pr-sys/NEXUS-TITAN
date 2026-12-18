from copy import deepcopy
from datetime import datetime, timedelta, timezone
import random

import pytest
from scripts.run_agent_session_review import session_benchmark, diagnostic_priorities


def fixture(days=48, calls=60):
    rng = random.Random(42)
    start = datetime(2025,1,1,4,tzinfo=timezone.utc)
    events = []
    for day in range(days):
        for i in range(calls):
            t = start+timedelta(days=day, minutes=i)
            action = 'HOLD' if i%10==0 else 'BUY' if i%2 else 'SELL'
            correct = rng.random() < (.8 if day<24 else .5)
            events.append(dict(predicted_at=t.isoformat(), resolved_at=(t+timedelta(minutes=1)).isoformat(),
                               confirmation=action, confirmation_score=.95, calibrated=action, calibrated_score=.85,
                               up=correct if action=='BUY' else not correct,
                               observed_regime='TREND' if day<24 else 'NOISY'))
    return events


def test_matched_controls_and_session_uncertainty():
    report = session_benchmark(fixture(), source='SYNTHETIC')
    assert report['evaluated_sessions']==43
    assert report['opportunities']==43*60 and report['directional']==43*54
    assert report['mean_session_brier']['neutral']==.25
    assert all(len(v['intervals']['10'])==2 for v in report['comparisons'].values())
    assert not report['strategy_promotion_authorized'] and not report['independent_market_validation']
    assert report==session_benchmark(fixture(), source='SYNTHETIC')


def test_future_labels_cannot_change_current_selection():
    events=fixture(12)
    initial=session_benchmark(events, source='SYNTHETIC')
    modified=deepcopy(events)
    for event in modified[8*60:]:
        event['up']=not event['up']
    updated=session_benchmark(modified, source='SYNTHETIC')
    assert updated['sessions'][:3]==initial['sessions'][:3]
    assert updated['sessions'][3]['alpha']==initial['sessions'][3]['alpha']
    assert updated['sessions'][3]['trained_through']<updated['sessions'][3]['session']
    assert updated['cohort_sha256']!=initial['cohort_sha256']


def test_sparse_and_flat_are_not_scored_as_hits():
    rows=fixture(8)
    for row in rows[-60:]:
        row['up']=None
    r=session_benchmark(rows, source='USER_SUPPLIED_UNVERIFIED')
    assert r['evaluated_sessions']==2
    assert r['excluded']=={'WARMUP':5,'INSUFFICIENT_SESSION_CALLS':1}
    assert 'INSUFFICIENT_SESSIONS' in r['reasons']
    assert all(v['intervals']['2'] is None for v in r['comparisons'].values())


@pytest.mark.parametrize('change', ['duplicate','naive','bad_end','bad_score','bad_action','bad_target','different_action','invalid_regime','no_rows'])
def test_fail_closed(change):
    rows=fixture(6)
    if change=='duplicate': rows[1]=deepcopy(rows[0])
    elif change=='naive': rows[0]['predicted_at']=rows[0]['predicted_at'][:19]
    elif change=='bad_end': rows[0]['resolved_at']=rows[1]['resolved_at']
    elif change=='bad_score': rows[0]['confirmation_score']=float('nan')
    elif change=='bad_action': rows[0]['confirmation']='VETO'
    elif change=='bad_target': rows[0]['up']=1
    elif change=='different_action': rows[0]['calibrated']='SELL'
    elif change=='invalid_regime': rows[0]['observed_regime']=[]
    elif change=='no_rows': rows=[]
    with pytest.raises(ValueError): session_benchmark(rows, source='SYNTHETIC')


def test_unverified_source_only():
    with pytest.raises(ValueError): session_benchmark(fixture(6), source='AUTHENTICATED')


class Store:
    def __init__(self, rows): self.rows=rows
    def diagnostic_trial_review(self, identity): return self.rows[identity]


def trial(learning, reasons, parent=None):
    t=dict(reasons=reasons)
    if parent: t['parent_proposal_id']=parent
    return dict(trial=t, learning_id=learning, independent_evidence_count=0, human_review_required=True,
                strategy_promotion_authorized=False, weight_change_authorized=False)


def test_recurring_weakness_not_inflated_by_child_or_duplicate_reason():
    a,b,c=('diagnostic-trial:'+x*64 for x in 'abc')
    rows={a:trial('L1',['COST','COST','CALIBRATION']), b:trial('L1',['COST'],a),c:trial('L2',['COST'])}
    r=diagnostic_priorities(Store(rows),[c,b,a])
    cost=r['priorities'][0]
    assert cost['reason']=='COST' and cost['distinct_root_proposals']==2 and cost['recurring_across_records']
    assert len(cost['learning_ids'])==2 and len(cost['trial_ids'])==3
    assert r['independent_evidence_count']==0 and not r['weight_change_authorized']
    assert diagnostic_priorities(Store(rows),[a,b])['priorities'][0]['recurring_across_records'] is False


@pytest.mark.parametrize('case',['duplicate','bad_id','authority','bad_reasons'])
def test_diagnostic_rejection(case):
    a='diagnostic-trial:'+'a'*64
    rows={a:trial('L1',['COST'])}; ids=[a]
    if case=='duplicate': ids.append(a)
    elif case=='bad_id': ids=['not-a-trial']
    elif case=='authority': rows[a]['weight_change_authorized']=True
    elif case=='bad_reasons': rows[a]['trial']['reasons']=['']
    with pytest.raises(ValueError): diagnostic_priorities(Store(rows),ids)
