"""Local research scope checks, not authenticated quotes or global risk."""
from dataclasses import replace
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
import runpy

import pytest

from nexus_titan.intelligence.market_state import MarketStateBuilder
from nexus_titan.intelligence.pipeline import TradingIntelligencePipeline,PipelineStatus
from nexus_titan.intelligence.consensus import ConsensusEngine,Decision

fixture=runpy.run_path(str(Path(__file__).parent/"test_trading_intelligence_pipeline.py"))
market_state,proposals,request=(fixture[k] for k in ("market_state","proposals","request"))


@pytest.mark.parametrize("symbol",["BANKNIFTY"," NIFTY",None,123],ids=("other","space","none","numeric"))
def test_other_symbol_cannot_reuse_risk_approval(symbol):
    class Never:
        def size_and_validate(self,**kw):
            pytest.fail("Mismatched symbol must not reach risk adapter")
    result=TradingIntelligencePipeline(risk_engine=Never()).evaluate(market_state(),proposals(),request(symbol=symbol))
    assert result.status is PipelineStatus.RISK_REJECTED and result.risk_quantity==0


@pytest.mark.parametrize("lot",[True,0,-1,1.0],ids=("bool","zero","negative","float"))
def test_invalid_lot_blocks_risk(lot):
    result=TradingIntelligencePipeline().evaluate(market_state(),proposals(),request(lot_size=lot))
    assert result.status is PipelineStatus.RISK_REJECTED


@pytest.mark.parametrize("quantity",[51,10**13],ids=("odd-lot","oversize"))
def test_approved_quantity_must_be_bounded_whole_lots(quantity):
    class Stub:
        def size_and_validate(self,**kw):
            return SimpleNamespace(approved=True,quantity=quantity,reason="fixture")
    result=TradingIntelligencePipeline(risk_engine=Stub()).evaluate(market_state(),proposals(),request(lot_size=50))
    assert result.status is PipelineStatus.RISK_REJECTED


def test_same_evidence_alias_cannot_confirm_two_roles():
    a,b=proposals()
    result=ConsensusEngine().evaluate(market_state(),[a,replace(b,evidence_ref=" "+a.evidence_ref.upper()+" ")])
    assert result.decision is Decision.WAIT_FOR_CONFIRMATION


@pytest.mark.parametrize("fields",[{"stale":True},{"stale":0},{"missing_blocks":("regime",)},{"warnings":("bad",)}],
                         ids=("stale","coerced","missing","warning"))
def test_contradictory_quality_flags_block_consensus(fields):
    s=market_state()
    result=ConsensusEngine().evaluate(replace(s,quality=replace(s.quality,**fields)),proposals())
    assert result.decision is Decision.DATA_INVALID


@pytest.mark.parametrize("changes",[{"high":98},{"low":103},{"open":10**400},{"volume":10**400}],
                         ids=("high","low","overflow-price","overflow-volume"))
def test_bad_ohlcv_does_not_create_valid_market_state(changes):
    s=market_state()
    prices=dict(s.price_volume,**changes)
    state=MarketStateBuilder().build(exchange=s.exchange,symbol=s.symbol,interval=s.interval,
        event_time=s.event_time,ingest_time=s.ingest_time,price_volume=prices,
        regime=s.regime,options_flow=s.options_flow,context=s.context,provenance=s.provenance)
    assert state.quality.valid is False
    assert ConsensusEngine().evaluate(state,proposals()).decision is Decision.DATA_INVALID
