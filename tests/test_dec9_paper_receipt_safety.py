"""Malformed receipt structures must never authorize offline review or crash."""
from dataclasses import replace
from decimal import Decimal
import pytest
from test_stage186_190_batch import audited_signal, fills, roundtrip, replay, T
from test_stage181_185_batch import final, stress, oos, legs
from nexus_titan.data.stage185_derivatives_review_gate import DerivativesReviewReceipt
from nexus_titan.data.stage181_order_lifecycle import OrderLifecycleReceipt

@pytest.mark.parametrize('changes', [
    {'accepted': 1}, {'blockers': None}, {'signal_id': ''}, {'quote_id': '***'},
    {'contract_id': 'bad/id'}, {'dataset_sha256': 'x'}, {'tape_sha256': 'x'},
    {'decision_at': T.replace(tzinfo=None)}, {'decision_at': 'bad'},
    {'side': 'UNKNOWN'}, {'quantity': True}, {'quantity': '2'},
    {'max_slippage_bps': -1}, {'max_slippage_bps': True},
    {'bid': Decimal('NaN')}, {'ask': Decimal('Infinity')}, {'bid': Decimal('101')},
    {'bid': 99}, {'ask_depth': True}, {'bid_depth': -1},
])
def test_causal_receipt_shape(changes):
    result = fills(signal=replace(audited_signal(), **changes))
    assert not result.accepted and not result.fully_filled and not result.fills_sha256

@pytest.mark.parametrize('changes', [
    {'accepted': 1}, {'fully_filled': 1}, {'blockers': []}, {'signal_id': ''},
    {'fills_sha256': 'x'}, {'dataset_sha256': 'x'}, {'tape_sha256': 'x'},
    {'quantity': True}, {'quantity': '2'}, {'quantity': -1},
    {'last_fill_at': T.replace(tzinfo=None)}, {'average_price': Decimal('NaN')},
    {'average_price': Decimal('Infinity')}, {'average_price': '100'}, {'side': 'OPEN'},
])
def test_fill_receipt_shape(changes):
    result = roundtrip(entry=replace(fills(), **changes))
    assert not result.accepted and result.settlement is None

@pytest.mark.parametrize('quantity', [True, '2', Decimal('NaN'), Decimal('Infinity'), Decimal('-1')])
def test_lifecycle_receipt_shape(quantity):
    assert not final(lifecycle=OrderLifecycleReceipt(True, 'FILLED', quantity, ())).accepted_for_offline_paper_review

@pytest.mark.parametrize('changes', [{'scenario_count': True}, {'scenario_count': '2'}, {'scenario_count': 65}, {'blockers': None}])
def test_stress_receipt_shape(changes):
    assert not final(stress=replace(stress(), **changes)).accepted_for_offline_paper_review

@pytest.mark.parametrize('changes', [{'checked_folds': '2'}, {'checked_folds': 65}, {'positive_fold_ratio_bps': True}, {'positive_fold_ratio_bps': 10001}])
def test_oos_receipt_shape(changes):
    assert not final(oos=replace(oos(), **changes)).accepted_for_offline_paper_review

@pytest.mark.parametrize('blockers', [None, [], '', False])
def test_review_receipt_shape(blockers):
    result = replay(independent_review=DerivativesReviewReceipt(True, blockers))
    assert not result.accepted_for_offline_paper_review and result.net_pnl is None
    assert not result.live_trading_authorized and not result.autonomous_execution_authorized
