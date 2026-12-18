"""Stage37: opt-in durable strict-paper account, safety and rollback tests.

Synthetic only: these checks do not authenticate external identity or grant
broker routing. Legacy simulation mode intentionally remains unchanged.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
import pytest

from nexus_titan.virtual.order_manager import (
    VirtualAccount, TradingMode, OrderState,
)


def _account(tmp_path, *, strict=True, account_id="SAFE", callback=True, **options):
    return VirtualAccount(
        account_id,starting_capital=50000,state_dir=tmp_path,
        trading_mode=TradingMode.MANUAL_APPROVAL,
        require_pretrade_risk_check=True,
        approval_authorizer=(lambda actor, oid: actor=="OWNER") if callback else None,
        strict_paper_mode=strict,**options,
    )


def _buy(account):
    return account.submit_order(
        "ABC","BUY",1,entry_price=100,stop_price=95,
    )


def test_new_strict_account_is_durable_and_pending_by_default(tmp_path):
    a=_account(tmp_path)
    o=_buy(a)
    assert a.strict_paper_mode
    assert o.state is OrderState.PENDING_APPROVAL
    assert o.filled_qty==0
    assert a.durable_store.strict_mode(a.account_id)


def test_no_approval_cannot_fill_even_if_order_state_forged(tmp_path):
    a=_account(tmp_path)
    o=_buy(a)
    cash=a.cash_balance
    o.state=OrderState.ACCEPTED
    with pytest.raises(PermissionError,match="intact authenticated manual approval"):
        a.execute_fill(o.order_id,100)
    assert a.cash_balance==cash and not a.positions


def test_strict_account_rejects_mutated_or_lost_approval_receipt(tmp_path):
    a=_account(tmp_path)
    o=_buy(a)
    a.approve_order(o.order_id,"OWNER")
    o.quantity=2
    with pytest.raises(PermissionError,match="intact authenticated"):
        a.execute_fill(o.order_id,100)
    o.quantity=1
    o.approval=None
    with pytest.raises(PermissionError,match="intact authenticated"):
        a.execute_fill(o.order_id,100)


def test_strict_regular_buy_sell_cycle_and_manual_gates(tmp_path):
    a=_account(tmp_path)
    b=_buy(a)
    a.approve_order(b.order_id,"OWNER")
    a.execute_fill(b.order_id,100)
    assert a.positions["ABC"].quantity==1
    s=a.submit_order("ABC","SELL",1)
    assert s.state is OrderState.PENDING_APPROVAL
    with pytest.raises(PermissionError,match="intact authenticated"):
        a.execute_fill(s.order_id,105)
    a.approve_order(s.order_id,"OWNER")
    a.execute_fill(s.order_id,105)
    assert not a.positions and a.reconcile().is_reconciled


def test_strict_rejects_naked_sell_and_duplicate_pending_close(tmp_path):
    a=_account(tmp_path)
    with pytest.raises(PermissionError,match="existing long inventory"):
        a.submit_order("ABC","SELL",1)
    b=_buy(a);a.approve_order(b.order_id,"OWNER");a.execute_fill(b.order_id,100)
    s=a.submit_order("ABC","SELL",1)
    with pytest.raises(PermissionError,match="duplicate unfinished close"):
        a.submit_order("ABC","SELL",1)
    assert s.state is OrderState.PENDING_APPROVAL


def test_strict_mode_rejects_auto_paper_even_with_identity_callback(tmp_path):
    a=_account(tmp_path)
    with pytest.raises(PermissionError,match="permanently requires MANUAL"):
        a.set_trading_mode("AUTO_PAPER",actor="OWNER")
    assert a.trading_mode is TradingMode.MANUAL_APPROVAL


def test_strict_mode_persists_when_reopened_without_strict_constructor_flag(tmp_path):
    a=_account(tmp_path)
    b=_buy(a)
    restored=_account(tmp_path,strict=False)
    assert restored.strict_paper_mode
    assert restored.orders[b.order_id].state is OrderState.PENDING_APPROVAL
    restored.approve_order(b.order_id,"OWNER")
    restored.execute_fill(b.order_id,100)
    assert restored.positions["ABC"].quantity==1
    assert restored.reconcile().is_reconciled


def test_in_memory_strict_flag_downgrade_is_rejected(tmp_path):
    a=_account(tmp_path)
    a.strict_paper_mode=False
    with pytest.raises(PermissionError,match="cannot be downgraded"):
        _buy(a)
    with pytest.raises(PermissionError,match="cannot be downgraded"):
        a._sync_durable_store()


def test_strict_risk_flag_mutation_fails_closed_before_buy(tmp_path):
    a=_account(tmp_path)
    a.require_pretrade_risk_check=False
    with pytest.raises(PermissionError,match="risk/auth safety"):
        _buy(a)
    assert not a.orders


def test_strict_manual_mode_tamper_blocks_buy(tmp_path):
    a=_account(tmp_path)
    a.trading_mode=TradingMode.AUTO_PAPER
    with pytest.raises(PermissionError,match="manual/risk/auth"):
        _buy(a)


@pytest.mark.parametrize("invalid",[
    {"state_dir":None},
    {"trading_mode":TradingMode.AUTO_PAPER},
    {"require_pretrade_risk_check":False},
    {"approval_authorizer":None},
])
def test_strict_mode_requires_hardening_prerequisites(tmp_path,invalid):
    settings=dict(
        account_id="STRICT",starting_capital=50000,
        state_dir=tmp_path,
        trading_mode=TradingMode.MANUAL_APPROVAL,
        require_pretrade_risk_check=True,
        approval_authorizer=lambda actor,oid: True,
        strict_paper_mode=True,
    )
    settings.update(invalid)
    with pytest.raises(PermissionError,match="Strict paper mode requires"):
        VirtualAccount(**settings)


def test_strict_migration_needs_explicit_method_for_flat_legacy(tmp_path):
    a=_account(tmp_path,strict=False)
    assert not a.strict_paper_mode
    # A legacy account only has a durable identity after its first mutation.
    # Make and cancel a benign pending intent to establish that identity.
    old=_buy(a)
    a.cancel_order(old.order_id)
    with pytest.raises(PermissionError,match="cannot silently upgrade"):
        _account(tmp_path,strict=True)
    a.enable_strict_paper_mode()
    assert a.strict_paper_mode and a.durable_store.strict_mode("SAFE")
    a.enable_strict_paper_mode()
    restored=_account(tmp_path,strict=False)
    assert restored.strict_paper_mode


def test_strict_migration_rejects_open_order_or_inventory(tmp_path):
    a=_account(tmp_path,strict=False)
    o=_buy(a)
    with pytest.raises(PermissionError,match="requires flat durable manual"):
        a.enable_strict_paper_mode()
    assert not a.strict_paper_mode
    a.approve_order(o.order_id,"OWNER")
    a.execute_fill(o.order_id,100)
    with pytest.raises(PermissionError,match="requires flat durable manual"):
        a.enable_strict_paper_mode()
    assert not a.strict_paper_mode


def test_strict_restart_missing_authorizer_denies_new_operations(tmp_path):
    a=_account(tmp_path)
    _buy(a)
    restored=_account(tmp_path,strict=False,callback=False)
    with pytest.raises(PermissionError,match="manual/risk/auth"):
        restored.submit_order("XYZ","SELL",1)


def test_strict_kill_still_permits_protective_closure(tmp_path):
    a=_account(tmp_path)
    b=_buy(a);a.approve_order(b.order_id,"OWNER");a.execute_fill(b.order_id,100)
    exit_orders=a.emergency_square_off({"ABC":99})
    assert a.kill_switched
    assert exit_orders and exit_orders[0].is_emergency
    assert not a.positions and a.reconcile().is_reconciled
    with pytest.raises(PermissionError,match="intact authenticated|kill"):
        a.execute_fill(b.order_id,100)


def test_database_snapshot_refuses_strict_policy_downgrade(tmp_path):
    a=_account(tmp_path)
    a.strict_paper_mode=False
    with pytest.raises(PermissionError,match="cannot be downgraded"):
        a._sync_durable_store()
    with closing(sqlite3.connect(a.durable_store.db_path)) as con, con:
        row=con.execute("SELECT strict_paper_mode FROM account_state WHERE account_id='SAFE'").fetchone()
        assert row[0]==1


def test_legacy_paper_fixture_unchanged_and_live_still_disabled(tmp_path):
    legacy=VirtualAccount("LEGACY",starting_capital=50000,require_pretrade_risk_check=False)
    o=legacy.submit_order("ABC","BUY",1)
    legacy.execute_fill(o.order_id,100)
    assert legacy.positions["ABC"].quantity==1
    a=_account(tmp_path)
    with pytest.raises(ValueError,match="Live trading"):
        a.set_trading_mode(TradingMode.LIVE_DISABLED)


def test_shared_pending_exposure_withdrawal_and_restart(tmp_path):
    a = _account(tmp_path, max_portfolio_exposure_pct=2)
    order = a.submit_order("NIFTY_FUT", "BUY", 8, entry_price=100, stop_price=99,
                           instrument_type="FUTURES")
    before = a.paper_commitments()
    assert before["pending_notional"] == 800
    assert 160 < before["pending_cash_and_margin"] < 161
    with pytest.raises(ValueError, match="exposure cap"):
        a.adjust_capital(20000, "WITHDRAWAL")
    b = _account(tmp_path)
    assert b.paper_commitments() == before
    with pytest.raises(ValueError, match="risk gate"):
        b.submit_order("BANKNIFTY_OPT", "BUY", 3, entry_price=100, stop_price=99, instrument_type="OPTIONS")
    b.approve_order(order.order_id, "OWNER")
    b.execute_fill(order.order_id, 100, 3, idempotency_key="partial")
    assert b.paper_commitments()["position_exposure"] == 300
    assert b.paper_commitments()["pending_notional"] == 500
    b.execute_fill(order.order_id, 100, 3, idempotency_key="partial")
    b.cancel_order(order.order_id)
    assert b.paper_commitments()["pending_notional"] == 0
    assert b.reconcile().is_reconciled


def test_concurrent_submissions_share_one_budget(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    a = _account(tmp_path, max_portfolio_exposure_pct=2)
    launch = Barrier(2)
    def submit(symbol):
        launch.wait(timeout=5)
        try:
            return a.submit_order(symbol, "BUY", 6, entry_price=100, stop_price=99).state
        except ValueError as err:
            assert "risk gate" in str(err)
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(submit, ("A", "B")))
    assert result.count(OrderState.PENDING_APPROVAL) == 1 and result.count(None) == 1
    assert _account(tmp_path).paper_commitments()["pending_notional"] == 600


def test_fill_rechecks_other_reservations_and_own_remaining_quantity(tmp_path):
    a = _account(tmp_path, max_portfolio_exposure_pct=2)
    order = a.submit_order("A", "BUY", 6, entry_price=100, stop_price=99)
    a.submit_order("B", "BUY", 4, entry_price=100, stop_price=99)
    a.approve_order(order.order_id, "OWNER")
    assert a.execute_fill(order.order_id, 110, 2).state is OrderState.REJECTED
    assert not a.positions
    assert a.paper_commitments()["pending_notional"] == 400


def test_legacy_unpriced_pending_buy_blocks_new_reservations_but_can_cancel(tmp_path):
    import json
    a = _account(tmp_path)
    order = _buy(a)
    with closing(sqlite3.connect(a.durable_store.db_path)) as db, db:
        row = json.loads(db.execute("SELECT order_json FROM orders WHERE order_id=?", (order.order_id,)).fetchone()[0])
        row.pop("reservation_price")
        db.execute("UPDATE orders SET order_json=? WHERE order_id=?", (json.dumps(row), order.order_id))
    restored = _account(tmp_path)
    assert restored.paper_commitments()["status"] == "UNAVAILABLE_PENDING_ORDER_TERMS"
    with pytest.raises(ValueError, match="Unpriced pending"):
        _buy(restored)
    restored.cancel_order(order.order_id)
    assert _buy(restored).state is OrderState.PENDING_APPROVAL


def test_identity_provider_requires_exact_approval_and_terms_remain_current(tmp_path):
    a = _account(tmp_path)
    order = _buy(a)
    a.approval_authorizer = lambda actor, oid: "yes"
    with pytest.raises(PermissionError, match="rejected"):
        a.approve_order(order.order_id, "OWNER")
    def cancel_during_review(actor, oid):
        a.cancel_order(oid)
        return True
    a.approval_authorizer = cancel_during_review
    with pytest.raises(ValueError, match="pending"):
        a.approve_order(order.order_id, "OWNER")
    assert _account(tmp_path).orders[order.order_id].state is OrderState.CANCELLED


def test_repricing_existing_inventory_cannot_exceed_exposure_cap(tmp_path):
    account = _account(tmp_path, max_portfolio_exposure_pct=2)
    first = account.submit_order("ABC", "BUY", 8, entry_price=100, stop_price=99)
    account.approve_order(first.order_id, "OWNER")
    account.execute_fill(first.order_id, 100)
    addition = account.submit_order("ABC", "BUY", 1, entry_price=100, stop_price=99)
    account.approve_order(addition.order_id, "OWNER")
    assert account.execute_fill(addition.order_id, 115).state is OrderState.REJECTED
    assert "exposure cap" in addition.reject_reason
    assert account.positions["ABC"].quantity == 8
    assert _account(tmp_path).paper_commitments()["pending_notional"] == 0


def test_request_retry_after_restart_and_terminal_states(tmp_path):
    account = _account(tmp_path)
    terms = dict(entry_price=100, stop_price=99, client_order_id="strategy-run-15")
    first = account.submit_order("ABC", "BUY", 2, **terms)
    restored = _account(tmp_path)
    before = restored.paper_commitments()
    assert restored.submit_order("ABC", "BUY", 2, **terms).order_id == first.order_id
    assert restored.paper_commitments() == before
    with pytest.raises(ValueError, match="conflicts"):
        restored.submit_order("ABC", "BUY", 1, **terms)
    restored.cancel_order(first.order_id)
    assert restored.submit_order("ABC", "BUY", 2, **terms).state is OrderState.CANCELLED
    assert len(_account(tmp_path).orders) == 1


def test_failed_order_write_releases_budget_and_retry_is_unique(tmp_path):
    account = _account(tmp_path)
    path = account.durable_store.db_path
    terms = dict(entry_price=100, stop_price=99, client_order_id="interrupted")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TRIGGER simulated_failure BEFORE INSERT ON orders BEGIN SELECT RAISE(ABORT, 'interrupted'); END")
    with pytest.raises(sqlite3.IntegrityError, match="interrupted"):
        account.submit_order("ABC", "BUY", 2, **terms)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER simulated_failure")
    restored = _account(tmp_path)
    assert restored.paper_commitments()["pending_notional"] == 0
    assert restored.submit_order("ABC", "BUY", 2, **terms).state is OrderState.PENDING_APPROVAL
    assert len(_account(tmp_path).orders) == 1


def test_malformed_pending_quantity_fails_closed(tmp_path):
    import json
    account = _account(tmp_path)
    order = _buy(account)
    with closing(sqlite3.connect(account.durable_store.db_path)) as db, db:
        row = json.loads(db.execute("SELECT order_json FROM orders WHERE order_id=?", (order.order_id,)).fetchone()[0])
        row["filled_qty"] = 2
        db.execute("UPDATE orders SET order_json=? WHERE order_id=?", (json.dumps(row), order.order_id))
    restored = _account(tmp_path)
    assert restored.paper_commitments()["status"] == "UNAVAILABLE_PENDING_ORDER_TERMS"
    with pytest.raises(ValueError, match="Inconsistent"):
        _buy(restored)


@pytest.mark.parametrize("column,value", [("initial_margin_pct", -20), ("kill_switched", 2),
                                          ("require_pretrade_risk_check", 2), ("cash_balance", float("inf"))])
def test_invalid_durable_strict_policy_cannot_resume(tmp_path, column, value):
    account = _account(tmp_path)
    with closing(sqlite3.connect(account.durable_store.db_path)) as db, db:
        db.execute(f"UPDATE account_state SET {column}=?", (value,))
    with pytest.raises(PermissionError, match="Invalid durable strict"):
        _account(tmp_path)


def test_changed_pending_price_cannot_release_budget_before_cancellation(tmp_path):
    account = _account(tmp_path, max_portfolio_exposure_pct=2)
    order = account.submit_order("A", "BUY", 10, entry_price=100, stop_price=99)
    order.reservation_price = 10
    assert account.paper_commitments()["status"] == "UNAVAILABLE_PENDING_ORDER_TERMS"
    with pytest.raises(ValueError, match="reserved terms"):
        _buy(account)
    with pytest.raises(ValueError, match="reserved terms"):
        account.approve_order(order.order_id, "OWNER")
    account.cancel_order(order.order_id)
    assert _buy(account).state is OrderState.PENDING_APPROVAL


def test_partial_completion_at_full_position_count_needs_no_extra_slot(tmp_path):
    a = _account(tmp_path)
    limit = a.risk_engine.config.max_concurrent_positions
    orders = [a.submit_order(f"QA-{i}", "BUY", 2, entry_price=100, stop_price=99) for i in range(limit)]
    first = orders[0]
    a.approve_order(first.order_id, "OWNER")
    assert a.execute_fill(first.order_id, 100, 1).state is OrderState.PARTIALLY_FILLED
    a = _account(tmp_path)
    with pytest.raises(ValueError, match="concurrent positions"):
        a.submit_order("NEW", "BUY", 1, entry_price=100, stop_price=99)
    assert a.execute_fill(first.order_id, 100, 1).state is OrderState.FILLED
    assert a.reconcile().is_reconciled


@pytest.mark.parametrize("strict", [False, True])
def test_production_blocks_new_buy_submission_approval_and_fill_but_not_exit(tmp_path, monkeypatch, strict):
    monkeypatch.setenv("TITAN_ENVIRONMENT", "test")
    a = _account(tmp_path, strict=strict)
    first = a.submit_order("ABC", "BUY", 2, entry_price=100, stop_price=95, client_order_id="first")
    a.approve_order(first.order_id, "OWNER")
    a.execute_fill(first.order_id, 100, 1, idempotency_key="first-fill")
    second = a.submit_order("DEF", "BUY", 1, entry_price=100, stop_price=95)
    cash, order_count = a.cash_balance, len(a.orders)
    monkeypatch.setenv("TITAN_ENVIRONMENT", "production")
    with pytest.raises(PermissionError, match="GLOBAL_PAPER_CUTOVER_NOT_VERIFIED"):
        a.submit_order("NEW", "BUY", 1, entry_price=100, stop_price=95)
    with pytest.raises(PermissionError, match="GLOBAL_PAPER_CUTOVER_NOT_VERIFIED"):
        a.approve_order(second.order_id, "OWNER")
    with pytest.raises(PermissionError, match="GLOBAL_PAPER_CUTOVER_NOT_VERIFIED"):
        a.execute_fill(first.order_id, 100, 1, idempotency_key="new-fill")
    assert a.cash_balance == cash and len(a.orders) == order_count
    assert a.execute_fill(first.order_id, 100, 1, idempotency_key="first-fill").filled_qty == 1
    a.cancel_order(second.order_id)
    a.cancel_order(first.order_id)
    a.emergency_square_off({"ABC": 100})
    assert not a.positions and a.reconcile().is_reconciled


def test_production_change_during_approval_callback_is_rechecked(tmp_path, monkeypatch):
    monkeypatch.setenv("TITAN_ENVIRONMENT", "test")
    a = _account(tmp_path)
    o = _buy(a)
    def authorizer(actor, oid):
        monkeypatch.setenv("TITAN_ENVIRONMENT", "production")
        return True
    a.approval_authorizer = authorizer
    with pytest.raises(PermissionError, match="GLOBAL_PAPER_CUTOVER_NOT_VERIFIED"):
        a.approve_order(o.order_id, "OWNER")
    assert o.state is OrderState.PENDING_APPROVAL and o.approval is None
