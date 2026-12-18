"""Continuation 203–206: offline integration and performance evidence."""
from dataclasses import replace
from itertools import repeat
from pathlib import Path
import runpy

import pytest

from nexus_titan.intelligence.consensus import ConsensusEngine, Decision, SignalProposal
from nexus_titan.operations.stage70_fo_integration_gate import Stage70AuditBlocked, inspect_stage70_fo_integration
from nexus_titan.research.strategy_lab import StrategyEvidence, compare_strategies
from nexus_titan.diagnostics.stage221_profile import ProfileCase, measure_case

ROOT = Path(__file__).resolve().parents[1]
H = "a"*64


@pytest.fixture
def consensus():
    h = runpy.run_path(str(ROOT/"tests/test_signal_consensus.py"))
    return h["state"](), h["proposal"]


@pytest.mark.parametrize("role", ["T02", "t02", " T02 "])
def test_duplicate_specialist_votes_never_count_as_confirmation(consensus, role):
    state, p = consensus
    result = ConsensusEngine().evaluate(state, [p("T02","BUY"), p(role,"BUY")])
    assert result.decision is Decision.WAIT_FOR_CONFIRMATION
    assert result.action is None


@pytest.mark.parametrize("proposal", [None, SignalProposal("a", [], "reason","ref","stop"),
    SignalProposal("a", "BUY", None,"ref","stop"), SignalProposal("a"*129,"BUY","reason","ref","stop")])
def test_malformed_specialist_proposal_fails_closed(consensus, proposal):
    state, _ = consensus
    assert ConsensusEngine().evaluate(state,[proposal]).decision is Decision.WAIT_FOR_CONFIRMATION


def test_infinite_proposal_stream_bounded(consensus):
    state, p = consensus
    assert ConsensusEngine().evaluate(state,repeat(p("T02","BUY"))).decision is Decision.WAIT_FOR_CONFIRMATION


def test_symlink_ancestor_of_source_root_rejected(tmp_path):
    real = tmp_path/"real"
    real.mkdir()
    (real/"repo").mkdir()
    alias = tmp_path/"alias"
    alias.symlink_to(real, target_is_directory=True)
    with pytest.raises(Stage70AuditBlocked, match="real local"):
        inspect_stage70_fo_integration(alias/"repo")


@pytest.fixture
def strategies():
    h = runpy.run_path(str(ROOT/"tests/test_stage6_strategy_lab.py"))
    return StrategyEvidence("champion", h["result"](), H, True, True, True), StrategyEvidence(
        "challenger", h["result"](ret=8), H, True, True, True)


@pytest.mark.parametrize("field,value", [
    ("dataset_manifest_verified","yes"), ("out_of_sample",1), ("costs_included","true"),
    ("dataset_fingerprint",123)])
def test_nonliteral_strategy_evidence_blocks_comparison(strategies, field, value):
    a,b = strategies
    result = compare_strategies(a,replace(b,**{field:value}))
    assert not result.eligible and not result.promotion_authorized
    assert result.score_delta == 0


@pytest.mark.parametrize("field,value", [
    ("total_trades",True), ("winning_trades",-1), ("losing_trades",15.0),
    ("profit_factor",-2), ("total_fees",-1), ("fill_ratio_percent",101),
    ("return_percent",10**1000), ("starting_capital",51000),
    ("instrument_type","FUTURES")])
def test_invalid_or_noncomparable_strategy_metrics_block(strategies,field,value):
    a,b = strategies
    result = compare_strategies(a,replace(b,result=replace(b.result,**{field:value})))
    assert not result.eligible and not result.challenger_outperformed
    assert not result.promotion_authorized


@pytest.mark.parametrize("start,end", [(True,3),(0,True),(-1,3),(0,10**25),(0,1.0)])
def test_profiler_rejects_forged_clock_samples(start,end):
    clock = iter([start,end])
    c = ProfileCase("qa",1,H,lambda:H,H)
    with pytest.raises(RuntimeError,match="timing"):
        measure_case(c,warmups=1,iterations=1,samples=3,clock=lambda:next(clock))


def test_profiler_integer_ceiling_is_exact_beyond_float_precision():
    elapsed = 2**54+1
    clock = iter([0,elapsed,elapsed,2*elapsed,2*elapsed,3*elapsed])
    c = ProfileCase("qa",1,H,lambda:H,H)
    m = measure_case(c,warmups=1,iterations=3,samples=3,clock=lambda:next(clock))
    assert m.sample_ns_per_call == ((elapsed+2)//3,)*3
    assert not m.rust_rewrite_authorized and not m.live_trading_authorized
