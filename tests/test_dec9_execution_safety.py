"""Adversarial research-only execution validation regressions."""
from dataclasses import replace
from decimal import localcontext
import pytest
from nexus_titan.virtual.microstructure import OrderBookSnapshot, MicrostructureConfig, MicrostructureSimulator
from nexus_titan.operations.stage136_execution_safety_gate import evaluate_execution_research
from nexus_titan.data.stage167_execution_fill_bounds import audit_fill


def book(**kw):
    fields = dict(symbol='NIFTY', timestamp='2026-12-08T04:00:00Z', bid_price=99.95,
                  ask_price=100., bid_qty=100, ask_qty=100, last_traded_price=100.)
    return OrderBookSnapshot(**(fields | kw))


@pytest.mark.parametrize('flag', ['is_halted', 'is_circuit_locked'])
@pytest.mark.parametrize('bad', [None, 0, 1, '', 'false'])
def test_market_state_requires_boolean(flag, bad):
    with pytest.raises(ValueError, match='booleans'):
        book(**{flag: bad})


@pytest.mark.parametrize('bad', [None, 0, '', 'false', True])
def test_optimistic_mode_requires_explicit_false(bad):
    with pytest.raises(ValueError):
        MicrostructureConfig(allow_optimistic_mid_fills=bad)


@pytest.mark.parametrize('flag', ['is_halted', 'is_circuit_locked'])
def test_market_stop_blocks_fill(flag):
    result = MicrostructureSimulator().evaluate_order_against_book(side='BUY', order_type='MARKET',
        requested_qty=1, lot_size=1, book=book(**{flag: True}))
    assert not result.accepted_for_fill and result.filled_qty == 0


def test_mutated_book_rechecked():
    snapshot = book()
    object.__setattr__(snapshot, 'is_halted', None)
    with pytest.raises(ValueError, match='booleans'):
        MicrostructureSimulator().evaluate_order_against_book(side='BUY', order_type='MARKET',
            requested_qty=1, lot_size=1, book=snapshot)


@pytest.mark.parametrize('change', [dict(fee_rate=-1), dict(fee_rate=1.1), dict(fee_rate=float('nan')),
    dict(brokerage_flat=-1), dict(brokerage_flat=float('inf')), dict(brokerage_flat=True)])
@pytest.mark.parametrize('limit', [99, 101])
def test_invalid_costs_rejected_even_without_fill(change, limit):
    args = dict(side='BUY', quantity=3, limit_price=limit, bid=99, ask=100, bid_size=5,
                ask_size=5, slippage=0, brokerage_flat=10, fee_rate=.001)
    with pytest.raises(ValueError, match='invalid cost inputs'):
        evaluate_execution_research(**(args | change))


@pytest.mark.parametrize('side,price,bound,accepted', [('BUY',100.01,1,True), ('SELL',99.99,1,True),
    ('BUY',100.01000001,1,False), ('SELL',99.98999999,1,False), ('BUY',99.9,0,True)])
def test_exact_slippage_boundary(side,price,bound,accepted):
    with localcontext() as ctx:
        ctx.prec = 2
        assert audit_fill(side=side, reference_price=100, fill_price=price, max_adverse_bps=bound).accepted is accepted


@pytest.mark.parametrize('field',['reference_price','fill_price','max_adverse_bps'])
def test_oversized_integer_rejected(field):
    args = dict(side='BUY', reference_price=100, fill_price=100, max_adverse_bps=1)
    assert not audit_fill(**(args | {field:10**1000})).accepted


def test_float_extremes_do_not_overflow_comparison():
    assert not audit_fill(side='BUY',reference_price=1e-308,fill_price=1e308,max_adverse_bps=1e308).accepted
    assert audit_fill(side='SELL',reference_price=1e-308,fill_price=1e308,max_adverse_bps=0).accepted
