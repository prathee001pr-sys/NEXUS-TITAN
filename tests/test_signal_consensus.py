from datetime import datetime, timezone
from nexus_titan.intelligence import MarketStateBuilder, ConsensusEngine, SignalProposal, Decision


def test_partial_specialist_stream_cannot_authorize_a_candidate():
    def interrupted_proposals():
        yield proposal("T02", "BUY")
        yield proposal("T05", "BUY")
        raise RuntimeError("private worker detail")

    result = ConsensusEngine().evaluate(state(), interrupted_proposals())
    assert result.decision is Decision.WAIT_FOR_CONFIRMATION
    assert result.action is None and result.supporting_roles == ()
    assert "private worker detail" not in str(result)


def state():
    now = datetime(2026, 11, 1, 9, 30, tzinfo=timezone.utc)
    return MarketStateBuilder().build(exchange="NSE", symbol="NIFTY", interval="1m",
        event_time=now, ingest_time=now,
        price_volume={"open": 100, "high": 102, "low": 99, "close": 101, "volume": 1000},
        regime={"label": "TRENDING"}, options_flow={"status": "NOT_APPLICABLE"},
        context={"events": []}, provenance={"source_id": "test-feed"})


def proposal(role, action):
    return SignalProposal(role, action, f"{role} reason", f"evidence:{role}", "close below support")


def test_agreement_only_proposes_candidate_not_order():
    result = ConsensusEngine().evaluate(state(), [proposal("T02", "BUY"), proposal("T05", "BUY")])
    assert result.decision is Decision.TRADE_CANDIDATE
    assert result.action == "BUY"
    assert result.confidence_label == "UNCALIBRATED"


def test_conflict_waits_for_confirmation():
    result = ConsensusEngine().evaluate(state(), [proposal("T02", "BUY"), proposal("T04", "SELL")])
    assert result.decision is Decision.WAIT_FOR_CONFIRMATION
    assert result.action is None


def test_hold_prevents_candidate():
    result = ConsensusEngine().evaluate(state(), [proposal("T02", "BUY"), proposal("T03", "HOLD")])
    assert result.decision is Decision.WAIT_FOR_CONFIRMATION


def test_no_proposals_means_no_trade():
    assert ConsensusEngine().evaluate(state(), []).decision is Decision.NO_TRADE


def test_incomplete_proposal_is_not_accepted():
    bad = SignalProposal("T02", "BUY", "", "", "")
    assert ConsensusEngine().evaluate(state(), [bad]).decision is Decision.WAIT_FOR_CONFIRMATION


def test_expected_roster_requires_every_specialist():
    engine = ConsensusEngine()
    proposals = [proposal("T02", "BUY"), proposal("T05", "BUY")]
    assert engine.evaluate(state(), proposals, expected_roles=("T02", "T05", "T08")).decision is Decision.WAIT_FOR_CONFIRMATION
    assert engine.evaluate(state(), proposals, expected_roles=("t02", " T05 ")).decision is Decision.TRADE_CANDIDATE
    assert engine.evaluate(state(), [], expected_roles=("T02", "T05")).action is None
    assert engine.evaluate(state(), proposals, expected_roles=("T02", "T08")).action is None


def test_expected_roster_does_not_relax_conflict_or_hold():
    engine = ConsensusEngine()
    for action in ("SELL", "HOLD"):
        result = engine.evaluate(state(), [proposal("T02", "BUY"), proposal("T05", action)],
                                 expected_roles=("T02", "T05"))
        assert result.decision is Decision.WAIT_FOR_CONFIRMATION and result.action is None


def test_invalid_roster_fails_closed():
    engine = ConsensusEngine()
    proposals = [proposal("T02", "BUY"), proposal("T05", "BUY")]
    for roster in ((), ("T02",), ("T02", "t02"), ("T02", "T05"+chr(0)),
                   ["T02", "T05"], ("T02", None)):
        result = engine.evaluate(state(), proposals, expected_roles=roster)
        assert result.decision is Decision.WAIT_FOR_CONFIRMATION and result.action is None
