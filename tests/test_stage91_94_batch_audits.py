"""Stage91-94 bounded synthetic-only audit regression checks."""
from dataclasses import replace
from pathlib import Path
import runpy
import pytest
from nexus_titan.operations.stage90_signed_valuation_history import capture_stage90_checkpoint, inspect_stage90_history
from nexus_titan.operations.stage91_performance_eligibility import evaluate_stage91
from nexus_titan.operations.stage92_accounting_reconciliation import reconcile_stage92
from nexus_titan.operations.stage93_recovery_consistency import inspect_stage93_recovery
from nexus_titan.operations.stage94_audit_boundary import inspect_stage94_boundary

fixture=runpy.run_path(str(Path(__file__).resolve().parent/'helpers/fo_synthetic_fixture.py'))
environment=fixture['environment']

def evidence(tmp_path):
    env=environment(tmp_path,lots=1)
    marks=[]
    for _ in range(3):
        env['clock'][0]+=1
        marks.append(capture_stage90_checkpoint(env['book'],env['boundary'],issuer_key=env['key'],quotes=(),previous=marks[-1] if marks else None))
    snap=env['book'].snapshot_local_synthetic_portfolio()
    history=inspect_stage90_history(env['boundary'],tuple(marks),current_snapshot=snap)
    return history,snap

def test_stage91_never_promotes_official_metrics(tmp_path):
    history,_=evidence(tmp_path)
    result=evaluate_stage91(history)
    assert result.exploratory_drawdown_allowed
    assert not result.official_performance_allowed and not result.live_trading_allowed
    assert not evaluate_stage91(replace(history,profit_factor=1.5)).exploratory_drawdown_allowed

def test_stage92_reconciles_and_detects_corruption(tmp_path):
    _,snap=evidence(tmp_path)
    assert reconcile_stage92(snap).consistent
    assert not reconcile_stage92(replace(snap,available_cents=snap.available_cents+1)).consistent
    assert not reconcile_stage92(replace(snap,live_trading_enabled=True)).consistent

def test_stage93_requires_exact_recovery_head(tmp_path):
    history,snap=evidence(tmp_path)
    assert inspect_stage93_recovery(history,snap).consistent
    assert not inspect_stage93_recovery(history,replace(snap,journal_tip='f'*64)).consistent

def test_stage94_never_enables_live_execution(tmp_path):
    history,snap=evidence(tmp_path)
    verdict=inspect_stage94_boundary(history,snap)
    assert verdict.synthetic_research_readable
    assert not verdict.official_performance_allowed
    assert not verdict.broker_execution_allowed
    assert not inspect_stage94_boundary(history,replace(snap,broker_orders_transmitted=1)).synthetic_research_readable

@pytest.mark.parametrize('value',[None,{},'invalid'])
def test_stage91_rejects_untyped_input(value):
    with pytest.raises(TypeError):
        evaluate_stage91(value)


# Continuation 160: verify local snapshot and signed-history consistency screens.
@pytest.mark.parametrize('field,value', [
    ('eligible_for_exploratory_synthetic_drawdown', 1),
    ('exploratory_synthetic_drawdown_percent', float('nan')),
    ('exploratory_synthetic_drawdown_percent', float('inf')),
    ('exploratory_synthetic_drawdown_percent', -1),
    ('exploratory_synthetic_drawdown_percent', 101),
    ('exploratory_synthetic_drawdown_percent', True),
    ('checkpoint_count', True),
    ('checkpoint_count', 513),
    ('first_epoch', None),
    ('last_epoch', 0),
    ('broker_orders_transmitted', False),
])
def test_160_performance_invalid_history_fails_closed(tmp_path, field, value):
    history, _ = evidence(tmp_path)
    result = evaluate_stage91(replace(history, **{field: value}))
    assert not result.exploratory_drawdown_allowed and result.reasons
    assert not result.official_performance_allowed and not result.live_trading_allowed


@pytest.mark.parametrize('field,value', [
    ('entry_fees_cents', -1),
    ('exit_fees_cents', 1),
    ('entry_fees_cents', True),
    ('gross_entry_commitment_cents', 1),
    ('realized_gross_pnl_cents', 1),
    ('realized_gross_pnl_cents', None),
    ('remaining_cost_basis_cents', -1),
    ('paid_notional_cents', -1),
    ('cross_ledger_authority_verified', True),
    ('real_market_data_authenticated', True),
    ('broker_orders_transmitted', False),
])
def test_160_accounting_corrupt_components_denied(tmp_path, field, value):
    _, snapshot = evidence(tmp_path)
    result = reconcile_stage92(replace(snapshot, **{field: value}))
    assert not result.consistent and result.discrepancies
    assert not result.live_trading_allowed


@pytest.mark.parametrize('component,field,value', [
    ('history','checkpoint_count',None),
    ('history','checkpoint_count',True),
    ('history','last_checkpoint_sha256','invalid'),
    ('history','last_journal_revision',False),
    ('history','broker_orders_transmitted',False),
    ('snapshot','journal_revision',False),
    ('snapshot','risk_revision',-1),
    ('snapshot','kill_switch_active',0),
])
def test_160_recovery_metadata_denies_without_exception(tmp_path, component, field, value):
    history, snapshot = evidence(tmp_path)
    if component == 'history':
        history = replace(history, **{field: value})
    else:
        snapshot = replace(snapshot, **{field: value})
    result = inspect_stage93_recovery(history,snapshot)
    assert not result.consistent and result.reasons
    assert not result.orders_replayed and not result.live_trading_allowed


def test_160_matching_but_invalid_scope_and_head_denied(tmp_path):
    history, snapshot = evidence(tmp_path)
    history = replace(history, ledger_scope_sha256='bad', last_journal_tip='bad')
    snapshot = replace(snapshot, ledger_scope_sha256='bad', journal_tip='bad')
    assert not inspect_stage93_recovery(history, snapshot).consistent


def test_160_negative_money_cannot_hide_in_balanced_equations(tmp_path):
    _, snapshot = evidence(tmp_path)
    bad = replace(snapshot, paid_notional_cents=-5, paid_fees_cents=5,
                  entry_fees_cents=5)
    result = reconcile_stage92(bad)
    assert not result.consistent and 'INVALID_BALANCE' in result.discrepancies
