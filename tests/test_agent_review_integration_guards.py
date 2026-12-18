from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from nexus_titan.intelligence import ConsensusEngine, Decision, MarketStateBuilder, SignalProposal
from nexus_titan.intelligence.specialist_roles import SpecialistEvidence, adapt_specialist_evidence
from scripts.run_agent_cost_review import cost_guard_review
from test_agent_cost_review import fixture


def state():
    now = datetime(2026, 11, 1, 9, 30, tzinfo=timezone.utc)
    return MarketStateBuilder().build(exchange='NSE', symbol='NIFTY', interval='1m',
        event_time=now, ingest_time=now, price_volume=dict(open=100, high=102, low=99, close=101, volume=100),
        regime={'label':'TREND'}, options_flow={'status':'NOT_APPLICABLE'}, context={'events':[]},
        provenance={'source_id':'fixture'})


@pytest.mark.parametrize('change',['future','naive_event','naive_ingest','invalid_type'])
def test_replaced_state_time_cannot_pass_consensus(change):
    s=state()
    if change=='future': s=replace(s,event_time=s.ingest_time+timedelta(seconds=1))
    elif change=='naive_event': s=replace(s,event_time=s.event_time.replace(tzinfo=None))
    elif change=='naive_ingest': s=replace(s,ingest_time=s.ingest_time.replace(tzinfo=None))
    else: s=replace(s,event_time='2026-11-01')
    proposals=[SignalProposal(role,'BUY','reason',role,'invalidate') for role in ('A','B')]
    result=ConsensusEngine().evaluate(s,proposals)
    assert result.decision is Decision.DATA_INVALID and result.action is None


def test_valid_historical_state_still_passes():
    result=ConsensusEngine().evaluate(state(),[SignalProposal(role,'BUY','reason',role,'invalidate') for role in ('A','B')])
    assert result.decision is Decision.TRADE_CANDIDATE


@pytest.mark.parametrize('ref',['ｅｖｉｄｅｎｃｅ：１',' evidence:1 ','EVIDENCE:1','evidence:\t1','evidence:\u200b1'])
def test_adapter_rejects_normalized_duplicate_or_control_identity(ref):
    lanes=[SpecialistEvidence(role,'BUY','reason',identity,'invalidate') for role,identity in
           [('MARKET_STRUCTURE','evidence:1'),('TREND_REGIME',ref)]]
    with pytest.raises(ValueError): adapt_specialist_evidence(lanes)


def test_observed_empty_day_breaks_cost_guard_without_fake_returns():
    bars,events=fixture([.2]*12)
    events=events[:100]+events[120:]
    r=cost_guard_review(bars,events,source='SYNTHETIC')
    assert r['zero_opportunity_sessions']==1 and r['total_sessions']==12
    assert r['evaluated'][0]['original']['10']['net_bps_per_opportunity'] is None
    assert r['evaluated'][0]['original']['10']['opportunities']==0
    assert all(not row['retain_calls'] for row in r['evaluated'][1:6])
    assert r['evaluated'][6]['retain_calls'] is True
    assert r['summary']['10']['opportunities']==120 and r['scored_sessions']==6


def test_zero_opportunity_days_cannot_inflate_acceptance_sample():
    bars,events=fixture([.2]*30)
    r=cost_guard_review(bars,events[:120],source='SYNTHETIC')
    assert r['evaluated_sessions']==25 and r['scored_sessions']==1
    assert 'INSUFFICIENT_EVALUATED_SESSIONS' in r['reasons']
