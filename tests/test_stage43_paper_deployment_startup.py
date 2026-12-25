"""Stage43 paper-only startup: durable strict/gateway profile integration tests.

All test accounts and orders use temporary synthetic state, no external data,
broker API, or asserted real identity verification.
"""
from __future__ import annotations

from pathlib import Path
from datetime import date, datetime
import sqlite3
import json
import subprocess
import sys
import pytest

from nexus_titan.operations.paper_deployment import (
    PaperDeploymentBlocked, PaperDeploymentConfig, open_paper_only_deployment,
)
from nexus_titan.shadow.paper_intent_gateway import PaperIntentDenied
from nexus_titan.shadow.research_reservation_ledger import (
    DurableResearchShadowLedger, GuardedBuyAdmission, ResearchLedgerError,
)
from nexus_titan.data.instrument_master import PointInTimeContractSpec
from nexus_titan.risk.portfolio_risk import PortfolioRiskConfig
from nexus_titan.virtual.order_manager import VirtualAccount, TradingMode, OrderState


def _cfg(tmp_path, *, enabled=False, account_id="S43", capital=50000, **kw):
    values=dict(
        account_id=account_id, starting_capital=capital,
        virtual_state_dir=tmp_path/"virtual",
        research_db_path=tmp_path/"research.sqlite3",
        paper_orders_enabled=enabled, deployment_profile="RESEARCH_PAPER_ONLY",
    )
    values.update(kw)
    return PaperDeploymentConfig(**values)


def _open(cfg, callback=True):
    return open_paper_only_deployment(
        cfg,
        approval_authorizer=(lambda actor, order_id: actor=="OWNER") if callback else None,
    )


def test_bootstrap_is_read_only_by_default_but_durably_strict(tmp_path):
    cfg=_cfg(tmp_path)
    d=_open(cfg)
    status=d.status()
    assert status.read_only and not status.paper_intents_enabled
    assert status.strict_paper_mode and status.gateway_only_mode
    assert status.virtual_reconciled and status.research_ledger_verified
    assert d.virtual_account.durable_store.strict_mode("S43")
    assert d.virtual_account.durable_store.gateway_only("S43")
    assert d.research_ledger.guarded_paper_mode
    assert not d.virtual_account.orders
    with pytest.raises(PaperDeploymentBlocked,match="disabled by session config"):
        d.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)


def test_explicit_paper_permission_manual_buy_owned_sell_no_broker(tmp_path):
    d=_open(_cfg(tmp_path,enabled=True))
    assert d.status().paper_intents_enabled
    starting=d.virtual_account.cash_balance
    buy=d.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)
    assert buy.status=="PENDING_APPROVAL"
    assert d.virtual_account.cash_balance==starting
    with pytest.raises(PermissionError,match="denies direct submit_order"):
        d.virtual_account.submit_order("ABC","BUY",1,entry_price=100,stop_price=95)
    d.virtual_account.approve_order(buy.order_id,"OWNER")
    d.virtual_account.execute_fill(buy.order_id,100)
    assert d.virtual_account.positions["ABC"].quantity==1
    close=d.request_sell_to_close(symbol="ABC",quantity=1)
    assert close.status=="PENDING_APPROVAL"
    d.virtual_account.approve_order(close.order_id,"OWNER")
    d.virtual_account.execute_fill(close.order_id,103)
    assert not d.virtual_account.positions
    assert d.virtual_account.reconcile().is_reconciled
    status=d.status()
    assert status.paper_intents_enabled and not status.production_ready
    assert status.live_orders_transmitted==0
    assert not status.externally_authenticated_identity
    assert not status.cross_ledger_atomicity_verified
    assert not status.global_legacy_apis_disabled


def test_reopen_requires_explicit_opt_in_per_session(tmp_path):
    cfg=_cfg(tmp_path,enabled=True)
    first=_open(cfg)
    buy=first.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)
    reopened=_open(_cfg(tmp_path,enabled=False))
    assert reopened.virtual_account.orders[buy.order_id].state is OrderState.PENDING_APPROVAL
    assert reopened.status().read_only
    with pytest.raises(PaperDeploymentBlocked,match="disabled by session config"):
        reopened.request_sell_to_close(symbol="ABC",quantity=1)
    assert not reopened.status().production_ready


def test_restart_with_pending_manual_order_does_not_auto_fill(tmp_path):
    cfg=_cfg(tmp_path,enabled=True)
    first=_open(cfg)
    order=first.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)
    next_session=_open(cfg)
    assert next_session.virtual_account.orders[order.order_id].filled_qty==0
    assert next_session.status().paper_intents_enabled
    with pytest.raises(PermissionError,match="intact authenticated"):
        next_session.virtual_account.execute_fill(order.order_id,100)
    assert next_session.virtual_account.cash_balance==50000


def test_readonly_bootstrap_does_not_claim_external_auth_or_production(tmp_path):
    d=_open(_cfg(tmp_path,enabled=False))
    s=d.status()
    assert s.research_profile=="RESEARCH_PAPER_ONLY"
    assert s.live_trading_enabled is False
    assert s.live_orders_transmitted==0
    assert s.approved_for_strategy_promotion is False
    assert s.externally_authenticated_identity is False
    assert s.cross_ledger_atomicity_verified is False
    assert s.global_legacy_apis_disabled is False
    assert s.production_ready is False
    assert not hasattr(d,"submit_live_order")


@pytest.mark.parametrize("changes",[
    {"paper_orders_enabled":"yes"},
    {"paper_orders_enabled":1},
    {"deployment_profile":"LIVE"},
    {"deployment_profile":"AUTO_PAPER"},
    {"starting_capital":0},
    {"starting_capital":float("nan")},
    {"starting_capital":True},
    {"account_id":"../escape"},
    {"account_id":""},
    {"virtual_state_dir":"not-a-Path"},
])
def test_invalid_config_rejected_before_side_effects(tmp_path,changes):
    cfg=_cfg(tmp_path,**changes)
    with pytest.raises(PaperDeploymentBlocked):
        _open(cfg)
    assert not (tmp_path/"virtual").exists()


def test_missing_manual_identity_callback_is_blocked_before_file_creation(tmp_path):
    cfg=_cfg(tmp_path,enabled=True)
    with pytest.raises(PaperDeploymentBlocked,match="approval callback"):
        _open(cfg,callback=False)
    assert not cfg.research_db_path.exists()


def test_existing_legacy_account_never_silently_migrated(tmp_path):
    cfg=_cfg(tmp_path,enabled=True)
    v=VirtualAccount(
        "S43",starting_capital=50000,state_dir=cfg.virtual_state_dir,
        trading_mode=TradingMode.MANUAL_APPROVAL,require_pretrade_risk_check=True,
        approval_authorizer=lambda actor,oid: True,
    )
    v.submit_order("ABC","BUY",1,entry_price=100,stop_price=95)
    DurableResearchShadowLedger(cfg.research_db_path,account_id="S43",
                                 starting_capital=50000,guarded_paper_mode=True)
    with pytest.raises(PaperDeploymentBlocked,match="do not silently migrate"):
        _open(cfg)
    assert not v.strict_paper_mode and not v.gateway_only_mode


def test_existing_strict_account_without_gateway_only_rejected(tmp_path):
    cfg=_cfg(tmp_path,enabled=True)
    v=VirtualAccount(
        "S43",starting_capital=50000,state_dir=cfg.virtual_state_dir,
        trading_mode=TradingMode.MANUAL_APPROVAL,require_pretrade_risk_check=True,
        approval_authorizer=lambda actor,oid: True,strict_paper_mode=True,
    )
    DurableResearchShadowLedger(cfg.research_db_path,account_id="S43",
                                 starting_capital=50000,guarded_paper_mode=True)
    with pytest.raises(PaperDeploymentBlocked,match=r"strict\+gateway-only"):
        _open(cfg)
    assert v.durable_store.strict_mode("S43")
    assert not v.durable_store.gateway_only("S43")


def test_partial_storage_pair_rejected_without_reset(tmp_path):
    cfg=_cfg(tmp_path)
    VirtualAccount(
        "S43",starting_capital=50000,state_dir=cfg.virtual_state_dir,
        trading_mode=TradingMode.MANUAL_APPROVAL,require_pretrade_risk_check=True,
        approval_authorizer=lambda actor,oid: True,strict_paper_mode=True,
    )
    with pytest.raises(PaperDeploymentBlocked,match="Incomplete"):
        _open(cfg)
    assert not cfg.research_db_path.exists()


def test_reopen_capital_mismatch_fails_closed(tmp_path):
    d=_open(_cfg(tmp_path,capital=50000))
    with pytest.raises(PaperDeploymentBlocked,match="initial capital mismatch"):
        _open(_cfg(tmp_path,capital=60000))
    assert d.virtual_account.initial_capital==50000


def test_same_sqlite_paths_rejected(tmp_path):
    cfg=_cfg(tmp_path,research_db_path=tmp_path/"virtual"/"S43_durable.db")
    with pytest.raises(PaperDeploymentBlocked,match="Distinct"):
        _open(cfg)
    assert not (tmp_path/"virtual").exists()


def test_restart_kill_mode_is_readonly_and_no_new_buy(tmp_path):
    cfg=_cfg(tmp_path,enabled=True)
    d=_open(cfg)
    buy=d.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)
    d.virtual_account.approve_order(buy.order_id,"OWNER")
    d.virtual_account.execute_fill(buy.order_id,100)
    d.virtual_account.emergency_square_off({"ABC":99})
    restarted=_open(cfg)
    assert restarted.virtual_account.kill_switched
    assert restarted.status().read_only
    with pytest.raises(PaperDeploymentBlocked,match="Emergency kill switch"):
        restarted.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)


def test_stale_process_handle_becomes_readonly(tmp_path):
    cfg=_cfg(tmp_path,enabled=True)
    first=_open(cfg)
    old=_open(cfg)
    first.virtual_account.adjust_capital(100,"TOP_UP")
    status=old.status()
    assert status.read_only and not status.paper_intents_enabled
    with pytest.raises(PaperDeploymentBlocked,match="stale"):
        old.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)
    fresh=_open(cfg)
    assert fresh.virtual_account.current_capital==50100
    assert fresh.status().paper_intents_enabled


def test_research_ledger_integrity_failure_rejects_startup(tmp_path):
    cfg=_cfg(tmp_path,enabled=True)
    d=_open(cfg)
    with sqlite3.connect(cfg.research_db_path) as con:
        con.execute("DELETE FROM account_safety WHERE account_id='S43'")
    with pytest.raises(PaperDeploymentBlocked,match="research ledger startup/integrity"):
        _open(cfg)
    with pytest.raises(ResearchLedgerError,match="state does not match audit"):
        d.research_ledger.verify_integrity()


def test_research_outstanding_reservation_blocks_new_intents(tmp_path):
    # A valid, synthetic guarded options reservation blocks new deployment
    # requests even when VirtualAccount's balance itself looks reconciled.
    d=_open(_cfg(tmp_path,enabled=True))
    _reserve_research(d.research_ledger)
    assert d.research_ledger.status().open_order_count==1
    assert d.research_ledger.verify_integrity()
    assert d.status().read_only
    with pytest.raises(PaperDeploymentBlocked,match="outstanding reservations"):
        d.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)


def test_durable_gateway_policy_cannot_be_switched_off_after_startup(tmp_path):
    d=_open(_cfg(tmp_path,enabled=True))
    d.virtual_account.gateway_only_mode=False
    assert d.status().read_only
    with pytest.raises(PaperDeploymentBlocked):
        d.request_buy(symbol="ABC",quantity=1,entry_price=100,stop_price=95)


def test_stage43_cli_smoke_outputs_only_bounded_synthetic_evidence():
    root=Path(__file__).resolve().parents[1]
    proc=subprocess.run(
        [sys.executable,str(root/"scripts"/"run_stage43_paper_deployment_smoke.py")],
        text=True,capture_output=True,check=False,cwd=root,timeout=45,
    )
    assert proc.returncode==0,proc.stderr
    report=json.loads(proc.stdout)
    assert report["all_checks_passed"]
    assert report["checks_passed"]==report["checks_total"]==10
    assert report["live_orders_transmitted"]==0
    assert report["production_ready"] is False
    assert report["cross_ledger_atomicity_verified"] is False
    assert report["externally_authenticated_identity"] is False


def test_health_distinguishes_flat_buy_gate_from_owned_exit_and_tracks_holds(tmp_path):
    cfg = _cfg(tmp_path, enabled=True)
    session = _open(cfg)
    before = session.status()
    assert before.new_buy_ready and not before.buy_blockers
    buy = session.request_buy(symbol="ABC", quantity=2, entry_price=100, stop_price=95)
    pending = session.status()
    assert not pending.new_buy_ready and pending.paper_intents_enabled
    assert "unfinished orders" in pending.buy_blockers[0]
    assert pending.pending_notional == 200 and pending.pending_cash_and_margin >= 200
    assert pending.uncommitted_cash == 50000 - pending.pending_cash_and_margin
    assert pending.account_revision > before.account_revision
    session = _open(cfg)
    assert pending == session.status()
    v = session.virtual_account
    v.approve_order(buy.order_id, "OWNER")
    v.execute_fill(buy.order_id, 100, fill_qty=1)
    partial = session.status()
    assert partial.pending_notional == 100 and not partial.new_buy_ready
    assert partial.uncommitted_cash == v.cash_balance - partial.pending_cash_and_margin
    v.execute_fill(buy.order_id, 100)
    owned = session.status()
    assert not owned.new_buy_ready and "not flat" in owned.buy_blockers[0]
    assert owned.pending_cash_and_margin == 0
    sell = session.request_sell_to_close(symbol="ABC", quantity=2)
    v.approve_order(sell.order_id, "OWNER")
    v.execute_fill(sell.order_id, 100)
    assert session.status().new_buy_ready


def test_gateway_rechecks_starting_capital_even_with_matching_account_id(tmp_path):
    session = _open(_cfg(tmp_path, enabled=True))
    other = DurableResearchShadowLedger(tmp_path / "other.db", account_id="S43",
                                        starting_capital=50100, guarded_paper_mode=True)
    v = session.virtual_account
    with pytest.raises(PermissionError, match="preflight"):
        v._submit_guarded_paper_intent(other, paper_trading_enabled=True, symbol="ABC",
                                       side="BUY", quantity=1, entry_price=100, stop_price=95)
    assert not v.orders and v.paper_commitments()["pending_notional"] == 0


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_sqlite_sidecars_cannot_become_research_databases(tmp_path, suffix):
    path = tmp_path / "virtual" / ("S43_durable.db" + suffix)
    with pytest.raises(PaperDeploymentBlocked, match="Overlapping"):
        _open(_cfg(tmp_path, research_db_path=path))
    assert not path.parent.exists()
    path.parent.mkdir()
    path.write_bytes(b"unrecovered")
    with pytest.raises(PaperDeploymentBlocked, match="Orphaned"):
        _open(_cfg(tmp_path))
    assert path.read_bytes() == b"unrecovered"


def test_missing_or_linked_database_blocks_health_without_recreating_file(tmp_path):
    cfg = _cfg(tmp_path, enabled=True)
    d = _open(cfg)
    alias = tmp_path / "alias.db"
    alias.hardlink_to(cfg.research_db_path)
    with pytest.raises(PaperDeploymentBlocked, match="aliased"):
        _open(cfg)
    assert d.status().read_only
    cfg.research_db_path.unlink()
    status = d.status()
    assert status.read_only and not status.new_buy_ready and status.uncommitted_cash is None
    assert not cfg.research_db_path.exists()


def _reserve_research(ledger):
    contract=PointInTimeContractSpec(
        symbol="NIFTYOPT",underlying="NIFTY",exchange="NSE",segment="OPTIONS",
        lot_size=25,tick_size=0.05,freeze_quantity=1000,max_lots_per_trade=10,
        strike_step=50.0,expiry_date=date(2026,11,5),
        effective_from=date(2026,11,1),effective_to=date(2026,11,5),
        source_reference="synthetic/not-licensed-real-data",source_verified=True,
    )
    ledger.reserve_buy_guarded(
        order_id="S43-PENDING",contract=contract,strike=100.0,
        option_type="CE",lots=2,
        as_of=datetime.fromisoformat("2026-11-03T09:16:00+05:30"),
        max_unit_premium=6.0,fee_buffer=25.0,
        admission=GuardedBuyAdmission(
            paper_trading_enabled=True,risk_config=PortfolioRiskConfig(),
            stop_price=5.0,bid=5.0,ask=5.5,ask_quantity=400,
            expected_edge_bps=2000.0,slippage_bps=1.0,
            realized_daily_loss_pct=0.0,consecutive_losses=0,
            current_drawdown_pct=0.0,
        ),
    )


def test_paired_legacy_handle_observes_virtual_holds_and_release(tmp_path):
    cfg = _cfg(tmp_path, enabled=True)
    d = _open(cfg)
    other = DurableResearchShadowLedger(cfg.research_db_path, account_id="S43", starting_capital=50000)
    buy = d.request_buy(symbol="ABC", quantity=2, entry_price=100, stop_price=95)
    with pytest.raises(ResearchLedgerError, match="unfinished"):
        _reserve_research(other)
    d = _open(cfg)
    d.virtual_account.approve_order(buy.order_id, "OWNER")
    d.virtual_account.execute_fill(buy.order_id, 100, fill_qty=1)
    with pytest.raises(ResearchLedgerError, match="not flat"):
        _reserve_research(other)
    assert other.status().reserved_cash == 0


def test_paired_reservation_blocks_withdrawal_and_survives_rejected_write(tmp_path):
    cfg = _cfg(tmp_path, enabled=True)
    d = _open(cfg)
    pending = d.request_buy(symbol="ABC", quantity=1, entry_price=100, stop_price=95)
    d.virtual_account.cancel_order(pending.order_id)
    _reserve_research(d.research_ledger)
    with pytest.raises(PermissionError, match="committed"):
        d.virtual_account.adjust_capital(100, "WITHDRAWAL")
    reopened = _open(cfg)
    assert reopened.virtual_account.cash_balance == 50000 and reopened.status().read_only
    reopened.research_ledger.cancel("S43-PENDING")
    assert reopened.status().new_buy_ready
    reopened.virtual_account.adjust_capital(100, "WITHDRAWAL")
    with pytest.raises(ResearchLedgerError, match="depleted"):
        _reserve_research(reopened.research_ledger)


def test_research_and_virtual_compete_after_both_pass_initial_checks(tmp_path, monkeypatch):
    from threading import Barrier
    from concurrent.futures import ThreadPoolExecutor

    cfg = _cfg(tmp_path, enabled=True)
    d = _open(cfg)
    competing = _open(cfg)
    gate = Barrier(2, timeout=5)
    store = d.virtual_account.durable_store
    original = store.save_snapshot

    def delayed(**kwargs):
        gate.wait()
        return original(**kwargs)

    monkeypatch.setattr(store, "save_snapshot", delayed)

    def virtual():
        try:
            d.request_buy(symbol="ABC", quantity=1, entry_price=100, stop_price=95)
            return True
        except PermissionError as exc:
            assert "committed" in str(exc)
            return False

    def research():
        gate.wait()
        try:
            _reserve_research(competing.research_ledger)
            return True
        except ResearchLedgerError as exc:
            assert "unfinished" in str(exc)
            return False

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(fn) for fn in (virtual, research)]
        results = [f.result(timeout=15) for f in futures]
    assert sum(results) == 1
    restored = _open(cfg)
    assert [bool(restored.status().pending_notional),
            bool(restored.research_ledger.status().reserved_cash)] == results
    assert not restored.status().new_buy_ready


def test_pair_tamper_rejects_restart_and_research_reservation(tmp_path):
    cfg = _cfg(tmp_path, enabled=True)
    d = _open(cfg)
    with sqlite3.connect(cfg.research_db_path) as con:
        con.execute("DELETE FROM virtual_peers")
    with pytest.raises(ResearchLedgerError, match="audit"):
        _reserve_research(d.research_ledger)
    with pytest.raises(PaperDeploymentBlocked, match="integrity"):
        _open(cfg)
