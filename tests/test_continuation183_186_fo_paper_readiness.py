"""Research-only regressions for broker denial, signed risk and F&O paper accounting."""
from dataclasses import replace
from decimal import localcontext
from pathlib import Path
import runpy

import pytest

from nexus_titan.core.permissions import Action, Decision, decide
from nexus_titan.operations.fo_risk_boundary import SyntheticFORiskBlocked
from nexus_titan.operations.fo_closed_trade_pipeline import PaperExecutionAssumptions
from nexus_titan.operations.paper_controls import PaperOperationBlocked
from nexus_titan.operations.stage132_fo_research_gate import review_fo_research
from nexus_titan.operations.stage96_accounting_review import (
    FOAccountingBlocked, reconcile_fo_snapshot, selected_fo_scorecard,
)

ROOT = Path(__file__).resolve().parents[1]
paper = runpy.run_path(str(ROOT / 'tests/test_stage95_fo_closed_trade_pipeline.py'))
accounting = runpy.run_path(str(ROOT / 'tests/test_stage96_accounting_review.py'))


@pytest.mark.parametrize('action', [Action.BROKER_CONNECT, Action.LOAD_BROKER_CREDENTIALS])
@pytest.mark.parametrize('enabled', [False, True])
def test_broker_and_credential_actions_denied(action, enabled):
    assert decide(action, paper_trading_enabled=enabled) is Decision.DENY


@pytest.mark.parametrize('enabled', [1, 'true', [], object(), None])
def test_no_truthy_permission_coercion(enabled):
    assert decide(Action.PAPER_TRADE, paper_trading_enabled=enabled) is Decision.DENY


@pytest.mark.parametrize('action', ['read', 'paper_trade', 'live_trade', [], None])
def test_serialized_or_malformed_action_cannot_authorize(action):
    assert decide(action, paper_trading_enabled=True) is Decision.DENY


@pytest.mark.parametrize('margin,capital,expected', [
    (0, 50000, 'DECLARED_MARGIN_BELOW_LONG_PREMIUM_DEBIT'),
    (9999, 50000, 'DECLARED_MARGIN_BELOW_LONG_PREMIUM_DEBIT'),
    (10000, 100, 'INSUFFICIENT_ESTIMATED_CAPITAL'),
    (10000, 50000, 'UNVERIFIED_MARKET_DATA_AND_MARGIN'),
])
def test_margin_evidence_remains_no_go(margin, capital, expected):
    result = review_fo_research(
        underlying='NIFTY', expiry='2026-11-26', strike=25000, side='CE',
        as_of='2026-11-11', spot=25100, years=.04, volatility=.2, rate=.06,
        premium=200, quantity=50, capital=capital, brokerage=20,
        other_fees=10, slippage_per_unit=1, margin_requirement=margin)
    assert expected in result.reasons
    assert 'UNVERIFIED_MARKET_DATA_AND_MARGIN' in result.reasons
    assert not result.paper_trading_approved and not result.live_trading_enabled
    assert result.verdict == 'RESEARCH_ONLY_NO_GO'


@pytest.mark.parametrize('signature', ['é'*64, 'g'*64, 'a'*63, '', None])
def test_invalid_risk_signature_is_a_typed_veto(tmp_path, signature):
    env, pipeline = paper['setup'](tmp_path)
    helper = paper['helper']
    op = helper['opening'](env)
    permit = replace(helper['issue'](env, op), signature_hex=signature)
    snapshot = pipeline.gateway.snapshot()
    with pytest.raises(SyntheticFORiskBlocked):
        env['boundary'].verify(permit, op, scope=snapshot.ledger_scope_sha256,
            revision=snapshot.journal_revision, tip=snapshot.journal_tip,
            risk_revision=snapshot.risk_revision, now_epoch=env['clock'][0])
    assert pipeline.gateway.snapshot().journal_revision == 0


@pytest.mark.parametrize('bad', [None, 0, 1, 'false'])
def test_ambiguous_kill_switch_veto(tmp_path, bad):
    env, pipeline = paper['setup'](tmp_path)
    helper = paper['helper']
    op = helper['opening'](env)
    permit = helper['issue'](env, op)
    with pytest.raises(SyntheticFORiskBlocked):
        env['boundary'].review(op, permit.telemetry, env['clock'][0], bad, {})
    assert pipeline.gateway.snapshot().journal_revision == 0


def test_slippage_cannot_exceed_bounded_price():
    with pytest.raises(PaperOperationBlocked):
        PaperExecutionAssumptions().price('BUY', 10**12, 10**12, 1)


def test_fee_conversion_is_decimal_context_independent(tmp_path):
    env, pipeline = paper['setup'](tmp_path)
    op = paper['helper']['opening'](env)
    args = dict(symbol=op.symbol, side='BUY', quantity=25, bid_cents=535, ask_cents=540)
    expected = pipeline.terms(**args)
    with localcontext() as ctx:
        ctx.prec = 2
        actual = pipeline.terms(**args)
    assert actual == expected


@pytest.mark.parametrize('field,value', [
    ('realized_gross_pnl_cents', 249),
    ('realized_gross_pnl_cents', 301),
    ('paid_fees_cents', 49),
    ('initial_cents', 0),
])
def test_invalid_account_fee_evidence_rejected(field, value):
    snapshot = accounting['base']()
    setattr(snapshot, field, value)
    with pytest.raises(FOAccountingBlocked):
        reconcile_fo_snapshot(snapshot)


@pytest.mark.parametrize('field,value', [
    ('open_hold_cents', True), ('open_quantity', '10'),
    ('remaining_entry_fees_cents', 41),
])
def test_invalid_position_evidence_rejected(field, value):
    snapshot = accounting['base'](True)
    setattr(snapshot.orders[0], field, value)
    with pytest.raises(FOAccountingBlocked):
        reconcile_fo_snapshot(snapshot)


def test_valuation_quantity_must_be_exact_integer():
    v = accounting['valuation']()
    v.open_quantity = 10.0
    with pytest.raises(FOAccountingBlocked):
        reconcile_fo_snapshot(accounting['base'](True), v)


@pytest.mark.parametrize('market', ['NIFTY', 'BANKNIFTY'])
@pytest.mark.parametrize('kind', ['CE', 'PE'])
def test_existing_signed_lifecycle_and_accounting_agree(tmp_path, market, kind):
    env, pipeline = paper['setup'](tmp_path, underlying=market, option_type=kind)
    op, _ = paper['open_order'](env, pipeline, market)
    paper['fill_order'](env, pipeline, op)
    assert selected_fo_scorecard(pipeline)['synthetic_equity_cents'] is None
    paper['fill_order'](env, pipeline, op, fill_id='fill-2')
    paper['close_order'](env, pipeline, op.order_id)
    paper['close_order'](env, pipeline, op.order_id, operation_id='close-2')
    report = selected_fo_scorecard(pipeline)
    performance = pipeline.dashboard()['performance']
    assert report['realized_net_pnl_cents'] == performance['realized_net_pnl_cents']
    assert report['journal_sha256'] == performance['journal_sha256']
    assert report['position_count'] == 0 and report['closed_position_count'] == 1
    assert report['profit_factor'] is None and report['max_drawdown_percent'] is None
    assert not report['live_trading_enabled'] and report['broker_orders_transmitted'] == 0
