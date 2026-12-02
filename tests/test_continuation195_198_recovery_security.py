"""Offline recovery, accounting and security evidence regression tests."""
import ast
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path
import runpy
import secrets

import pytest

from nexus_titan.core.security_gates import CryptographicApprovalVerifier, evaluate_g0_to_g9_quality_gates
from nexus_titan.operations.multi_ledger_recovery_audit import _cent_exact, Stage54ReconciliationBlocked
from nexus_titan.operations.stage96_accounting_review import reconcile_fo_snapshot, FOAccountingBlocked
from nexus_titan.operations.release_security_audit import _methods_in, _read_checked_file

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("value", [Decimal("123.456"), Decimal("0.000000000000001"),
                                   Decimal("9000000000000.01"), Decimal("NaN"), -1, True])
def test_exact_cent_rejects_bad_values_even_under_low_precision(value):
    with localcontext() as ctx:
        ctx.prec = 2
        with pytest.raises(Stage54ReconciliationBlocked):
            _cent_exact(value)


@pytest.mark.parametrize("value,expected", [
    (Decimal("12345.6700"), 1234567), (Decimal("0E-100000"), 0),
    (Decimal("9000000000000"), 900000000000000),
])
def test_exact_cent_independent_of_decimal_context(value, expected):
    with localcontext() as ctx:
        ctx.prec = 2
        assert _cent_exact(value) == expected


def accounting_helpers():
    return runpy.run_path(str(ROOT / "tests/test_stage96_accounting_review.py"))


@pytest.mark.parametrize("account", ["", " fo-a", "a\n", "a"*129, True])
def test_invalid_account_identity(account):
    s = accounting_helpers()["base"](True)
    s.account_id = account
    with pytest.raises(FOAccountingBlocked):
        reconcile_fo_snapshot(s)


def test_open_position_requires_positive_premium_basis():
    s = accounting_helpers()["base"](True)
    s.orders[0].remaining_premium_cents = 0
    s.remaining_cost_basis_cents = 40
    s.cash_cents = 49960
    with pytest.raises(FOAccountingBlocked, match="premium basis"):
        reconcile_fo_snapshot(s)


def test_same_head_revision_requires_exact_integer():
    h = accounting_helpers()
    v = h["valuation"]()
    v.journal_revision = 3.0
    with pytest.raises(FOAccountingBlocked):
        reconcile_fo_snapshot(h["base"](True), v)


def test_flat_snapshot_cannot_have_synthetic_open_exposure():
    h = accounting_helpers()
    v = h["valuation"]()
    v.open_quantity = 0
    v.portfolio_exposure_cents = 30
    v.estimated_exit_cost_cents = 30
    v.unrealized_net_pnl_cents = 0
    v.total_hypothetical_equity_cents = 50250
    with pytest.raises(FOAccountingBlocked, match="Flat account"):
        reconcile_fo_snapshot(h["base"](), v)


@pytest.mark.parametrize("source", [
    "pass", "class Other:\n    class Required: pass",
    "class Required: pass\nclass Required: pass",
])
def test_absent_nested_or_duplicate_class_is_not_empty_valid_interface(source):
    assert _methods_in(ast.parse(source), "Required") is None


def test_empty_top_level_class_is_valid_structural_shape_only():
    assert _methods_in(ast.parse("class Required: pass"), "Required") == set()


def test_bounded_source_read(tmp_path):
    p = tmp_path/"sample.py"
    p.write_bytes(b"x"*512001)
    with pytest.raises(ValueError, match="large"):
        _read_checked_file(tmp_path, "sample.py")


@pytest.mark.parametrize("roles", ["PROJECT_OWNER", (1,), (), ("",), ("a\n",)])
def test_verifier_does_not_coerce_roles(tmp_path, roles):
    with pytest.raises(ValueError):
        CryptographicApprovalVerifier(secrets.token_urlsafe(32), allowed_roles=roles, db_path=tmp_path/"replay.db")


@pytest.mark.parametrize("signature", ["é"*64, "f"*63, "F"*64, "g"*64])
def test_bad_signature_denied_without_consumption(tmp_path, signature):
    v = CryptographicApprovalVerifier(secrets.token_urlsafe(32), db_path=tmp_path/"replay.db")
    t = v.issue_token(token_id="qa", actor="owner", role="PROJECT_OWNER", target_entity_id="target",
                      snapshot_hash="snapshot", now_epoch=100)
    args = dict(expected_target_id="target", expected_snapshot_hash="snapshot", now_epoch=101)
    with pytest.raises(PermissionError):
        v.verify_and_consume(replace(t, signature_hex=signature), **args)
    assert v.verify_and_consume(t, **args)
    with pytest.raises(PermissionError):
        v.verify_and_consume(t, **args)


@pytest.mark.parametrize("clock", [-1, True, 10**13])
def test_invalid_approval_clock(tmp_path, clock):
    v = CryptographicApprovalVerifier(secrets.token_urlsafe(32), db_path=tmp_path/"replay.db")
    with pytest.raises(ValueError):
        v.issue_token(token_id="qa", actor="owner", role="PROJECT_OWNER", target_entity_id="target",
                      snapshot_hash="snapshot", now_epoch=clock)


@pytest.mark.parametrize("flag", ["golden_accounting_reconciled", "shadow_50k_reconciled",
                                  "test_run_success", "owner_release_signed",
                                  "has_licensed_15yr_dataset", "ops_recovery_verified"])
def test_release_evidence_flags_cannot_be_truthy_strings(flag):
    args = dict(tests_passed=1, tests_total=1, golden_accounting_reconciled=False, shadow_50k_reconciled=False)
    args[flag] = "yes"
    with pytest.raises(ValueError):
        evaluate_g0_to_g9_quality_gates(**args)


@pytest.mark.parametrize("flag", [False, 1, "yes", None])
def test_live_disabled_requires_literal_true(flag):
    with pytest.raises(PermissionError):
        evaluate_g0_to_g9_quality_gates(tests_passed=1, golden_accounting_reconciled=False,
                                        shadow_50k_reconciled=False, live_trading_disabled=flag)
