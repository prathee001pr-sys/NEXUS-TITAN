"""Regression for whole-lot risk sizing and fail-closed configuration."""
from dataclasses import replace

import pytest

from nexus_titan.risk.portfolio_risk import (
    InstrumentSpec, PortfolioRiskConfig, PortfolioRiskManager,
)


SPEC = InstrumentSpec("RESEARCH-ONLY",lot_size=25,tick_size=0.05,
                      max_lots_per_trade=10,freeze_quantity=62)


def evaluate(spec=SPEC,config=PortfolioRiskConfig(),**changes):
    args=dict(capital=100000,current_exposure=0,current_open_positions=0,
              realized_daily_loss_pct=0,consecutive_losses=0,
              entry_price=100,stop_price=95,current_drawdown_pct=0,side="BUY")
    args.update(changes)
    return PortfolioRiskManager(config).evaluate_order(spec=spec,**args)


@pytest.mark.parametrize("freeze,expected",[(24,0),(25,25),(26,25),(49,25),
                                            (50,50),(62,50),(249,200),(250,200)])
def test_freeze_never_allows_odd_lot(freeze,expected):
    result=evaluate(spec=replace(SPEC,freeze_quantity=freeze))
    assert result.quantity==expected
    assert result.approved is (expected>0)
    assert result.quantity%SPEC.lot_size==0
    assert result.quantity<=freeze


@pytest.mark.parametrize("side,stop",[("BUY",95),("SELL",105)])
def test_whole_lots_both_directions(side,stop):
    result=evaluate(side=side,stop_price=stop)
    assert result.approved and result.quantity==50
    assert result.risk_amount==250


@pytest.mark.parametrize("field,bad",[
    ("freeze_quantity",True),("freeze_quantity",0),("freeze_quantity",62.5),
    ("freeze_quantity","62"),("tick_size",True),("tick_size","0.05"),
    ("max_lots_per_trade",True),("max_lots_per_trade",0),
])
def test_malformed_spec_denied(field,bad):
    result=evaluate(spec=replace(SPEC,**{field:bad}))
    assert not result.approved and result.quantity==0


@pytest.mark.parametrize("field,bad",[
    ("max_concurrent_positions",True),("max_concurrent_positions",1.5),
    ("max_concurrent_positions","4"),("consecutive_loss_limit",True),
    ("consecutive_loss_limit",2.5),("consecutive_loss_limit","3"),
])
def test_malformed_risk_counts_denied(field,bad):
    result=evaluate(config=replace(PortfolioRiskConfig(),**{field:bad}))
    assert not result.approved and result.quantity==0


@pytest.mark.parametrize("changes",[
    {"realized_daily_loss_pct":3},{"current_drawdown_pct":10},
    {"consecutive_losses":3},{"current_open_positions":4},
    {"current_exposure":60000},
])
def test_existing_limits_still_deny(changes):
    result=evaluate(**changes)
    assert not result.approved and result.quantity==0


def test_wrong_configuration_and_false_spec_deny():
    assert not evaluate(config=None).approved
    assert not evaluate(spec=False).approved
