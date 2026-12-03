"""Continuation 207–210 synthetic precision, portfolio and evidence regressions."""
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from pathlib import Path
import runpy

import pytest

from nexus_titan.data.stage206_depth_snapshot import audit_depth_snapshot
from nexus_titan.data.stage207_liquidity_fill import audit_liquidity_fill
from nexus_titan.operations.stage76_fo_portfolio_risk_fence import Stage76RiskBlocked
from nexus_titan.intelligence.evidence_integrity import EvidenceEnvelope, verify_evidence_envelope

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)


@pytest.fixture
def depth_fixture():
    h = runpy.run_path(str(ROOT/"tests/test_stage206_210_batch.py"))
    return h["fixture_book"](), h["fixture_depth"]


@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("precision", [2, 4, 8])
def test_depth_and_fill_are_independent_of_caller_precision(depth_fixture,side,precision):
    book, depth_fn = depth_fixture
    d = depth_fn(book)
    expected = audit_liquidity_fill(book,depth=d,side=side,quantity=249,participation_bps=7777)
    assert expected.accepted
    with localcontext() as ctx:
        ctx.prec = precision
        altered = depth_fn(book)
        actual = audit_liquidity_fill(book,depth=altered,side=side,quantity=249,participation_bps=7777)
    assert d == altered
    assert actual == expected
    assert actual.filled_quantity == 232


def test_forged_depth_authority_rejected(depth_fixture):
    book, depth_fn = depth_fixture
    r = audit_liquidity_fill(book,depth=replace(depth_fn(book),live_trading_authorized=True),side="BUY",quantity=10)
    assert not r.accepted and not r.live_trading_authorized


def test_exact_slippage_cap_at_low_precision(depth_fixture):
    book, depth_fn = depth_fixture
    d = depth_fn(book)
    with localcontext() as ctx:
        ctx.prec = 2
        assert not audit_liquidity_fill(book,depth=d,side="BUY",quantity=250,max_adverse_slippage_bps=0).accepted


@pytest.fixture
def portfolio():
    return runpy.run_path(str(ROOT/"tests/test_stage76_fo_portfolio_risk_fence.py"))


@pytest.mark.parametrize("field,value",[
    ("option_debit_allocation_bps_rounded_up",1000.0),
    ("maximum_scenario_loss_bps_rounded_up",600.0),
    ("option_symbol"," NIFTYOPT"),
    ("option_symbol","NIFTY\nOPT"),
    ("blockers",([],)),
    ("checks",(None,)),
])
def test_portfolio_malformed_packet_rejected(portfolio,field,value):
    p = replace(portfolio["sample_packet"](),**{field:value})
    with pytest.raises(Stage76RiskBlocked):
        portfolio["review"](packets=(p,))


def test_distinct_ideas_cannot_reuse_same_packet_digest(portfolio):
    first = portfolio["sample_packet"]()
    second = replace(portfolio["sample_packet"]("BANKNIFTY",54000),research_packet_sha256=first.research_packet_sha256)
    with pytest.raises(Stage76RiskBlocked,match="Duplicate"):
        portfolio["review"](packets=(first,second))


def envelope(payload=None):
    return EvidenceEnvelope.build(evidence_id="qa",source_id="feed",payload={"close":100} if payload is None else payload,observed_at=NOW.isoformat())


@pytest.mark.parametrize("payload",[{1:"a"},{"x":float("nan")},{"x":"a"*65537},{"x":10**1000},
    {"x":["x"*65536]*16},{"x":[0]*10001}])
def test_invalid_or_oversized_evidence_payload(payload):
    with pytest.raises((ValueError,TypeError)):
        envelope(payload)


def test_evidence_builder_detaches_nested_input():
    payload={"prices":[100,101]}
    e=envelope(payload)
    payload["prices"][0]=99
    assert verify_evidence_envelope(e,now=NOW)==(True,())
    assert e.payload["prices"]==[100,101]


@pytest.mark.parametrize("field,value",[
    ("evidence_id"," qa"),("source_id","a"*129),("sha256","é"*64),
    ("payload",[]),("observed_at","x"*65)])
def test_bad_envelope_shape_rejected(field,value):
    assert not verify_evidence_envelope(replace(envelope(),**{field:value}),now=NOW)[0]


def test_recursive_payload_rejected_before_json_encoding():
    payload={}
    payload["self"]=payload
    with pytest.raises(ValueError):
        envelope(payload)


def test_duplicate_entry_exit_signal_identity_rejected():
    h=runpy.run_path(str(ROOT/"tests/test_stage186_190_batch.py"))
    exit_signal=h["signal"]("SELL",signal_id="s_BUY")
    exit_fills=tuple(replace(f,signal_id="s_BUY") for f in h["fill_events"]("SELL"))
    r=h["replay"](exit_signal=exit_signal,exit_fills=exit_fills)
    assert not r.accepted_for_offline_paper_review
    assert "duplicate entry/exit signal identity" in r.blockers
    assert not r.live_trading_authorized


@pytest.mark.parametrize("precision", [2, 8, 28, 50])
def test_partial_fill_fee_and_capacity_share_precision_contract(depth_fixture, precision):
    from nexus_titan.data.stage208_fee_sensitivity import audit_fee_sensitivity
    from nexus_titan.data.stage209_capacity_stress import audit_capacity_stress
    h=runpy.run_path(str(ROOT/"tests/test_stage206_210_batch.py"))
    book, depth_fn=depth_fixture
    d=depth_fn(book)
    fill=audit_liquidity_fill(book,depth=d,side="BUY",quantity=400)
    expected=audit_fee_sensitivity(fill,scenario=h["fee_scenario"]())
    expected_stress=audit_capacity_stress(book,depth=d,side="BUY",cases=h["capacities"](),fees=h["fee_scenario"]())
    assert expected.accepted and expected.monetary_notional==fill.execution_notional
    assert expected_stress.accepted
    with localcontext() as ctx:
        ctx.prec=precision
        assert audit_fee_sensitivity(fill,scenario=h["fee_scenario"]())==expected
        assert audit_capacity_stress(book,depth=d,side="BUY",cases=h["capacities"](),fees=h["fee_scenario"]())==expected_stress
