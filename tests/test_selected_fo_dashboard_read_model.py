"""Read-only dashboard projection of the actual selected synthetic account."""
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import runpy
import sqlite3

import pytest

from nexus_titan.dashboard.api_service import DashboardBackendService
from nexus_titan.dashboard.selected_fo_read_model import SelectedFOReadModel
from nexus_titan.operations.fo_risk_boundary import SyntheticFOOperation
from nexus_titan.operations.isolated_atomic_execution_book import Stage55IsolatedSyntheticExecutionBook
from nexus_titan.virtual.order_manager import VirtualAccount

helper=runpy.run_path(str(Path(__file__).parent/"helpers/fo_synthetic_fixture.py"))
environment,opening,issue,execute,reopen=(
    helper[k] for k in ("environment","opening","issue","execute","reopen"))


def test_default_dashboard_is_unattached(tmp_path):
    service=DashboardBackendService(VirtualAccount("LEGACY",1000),tmp_path/"missing.csv")
    status=service.get_selected_fo_status()
    assert status["status"]=="NOT_ATTACHED" and status["account"] is None
    assert status["live_trading_enabled"] is False
    assert service.get_system_telemetry()["selected_fo"]==status


def test_selected_account_separate_from_legacy(tmp_path):
    env=environment(tmp_path)
    legacy=VirtualAccount("LEGACY",1000)
    service=DashboardBackendService(legacy,tmp_path/"missing.csv",
                                    selected_fo_dashboard=SelectedFOReadModel(env["book"]))
    before=env["book"].snapshot_local_synthetic_portfolio()
    op=opening(env)
    execute(env,op,issue(env,op))
    after=env["book"].snapshot_local_synthetic_portfolio()
    status=service.get_system_telemetry()["selected_fo"]
    assert status["account"]["initial_cents"]==before.initial_cents
    allocation = status["account"]["gross_entry_allocation"]
    assert allocation["by_underlying"]["NIFTY"]["committed_cents"] == after.reserved_cents
    assert allocation["by_underlying"]["BANKNIFTY"]["committed_cents"] == 0
    assert allocation["portfolio_limit_cents"] - allocation["portfolio_remaining_cents"] == after.reserved_cents
    assert status["account"]["reserved_cents"]==after.reserved_cents>0
    assert status["account"]["available_cents"]==after.available_cents
    assert status["combined_legacy_account_cash_cents"] is None
    assert legacy.current_capital==1000
    assert status["journal_revision"]==after.journal_revision
    assert env["book"].snapshot_local_synthetic_portfolio()==after
    assert status["paper_order_actions_enabled"] is status["live_trading_enabled"] is False
    assert "order_id" not in json.dumps(status) and env["key"].hex() not in json.dumps(status)


def test_open_position_without_marks_has_no_equity(tmp_path):
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    fill=SyntheticFOOperation("FILL","fill",op.order_id,quantity=op.quantity,price_cents=op.price_cents)
    execute(env,fill,issue(env,fill))
    status=SelectedFOReadModel(env["book"]).snapshot()
    assert status["status"]=="LOCAL_SYNTHETIC_REVIEW_ONLY"
    assert status["account"]["open_positions"]==1
    assert status["account"]["synthetic_equity_cents"] is None
    assert status["account"]["unrealized_net_pnl_cents"] is None


def test_kill_switch_persists_in_display_after_restart(tmp_path):
    env=environment(tmp_path)
    env["book"].set_local_synthetic_kill_switch(active=True,operation_id="stop")
    status=SelectedFOReadModel(reopen(env)).snapshot()
    assert status["status"]=="LOCAL_SYNTHETIC_STOPPED"
    assert status["risk"]["kill_switch_active"] is True
    assert status["global_risk_veto_verified"] is False


def test_tampered_source_removes_balances(tmp_path):
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    view=SelectedFOReadModel(env["book"])
    assert view.snapshot()["account"] is not None
    with closing(sqlite3.connect(env["path"])) as db,db:
        db.execute("DELETE FROM execution_fo_permits")
    result=view.snapshot()
    assert result["status"]=="BLOCKED_LOCAL_EVIDENCE"
    assert result["account"] is result["risk"] is result["journal_revision"] is None
    assert str(tmp_path) not in json.dumps(result)


@pytest.mark.parametrize("changes",[
    {"paper_order_authorized":True},{"real_market_data_authenticated":True},
    {"cross_ledger_authority_verified":True},{"broker_orders_transmitted":False},
    {"reserved_cents":1},{"gross_entry_commitment_cents":1},{"kill_switch_active":1},
])
def test_malformed_snapshot_blocks_display(tmp_path,monkeypatch,changes):
    env=environment(tmp_path)
    bad=replace(env["book"].snapshot_local_synthetic_portfolio(),**changes)
    monkeypatch.setattr(env["book"],"snapshot_local_synthetic_portfolio",lambda:bad)
    result=SelectedFOReadModel(env["book"]).snapshot()
    assert result["status"]=="BLOCKED_LOCAL_EVIDENCE" and result["account"] is None


def test_unprotected_legacy_book_cannot_attach(tmp_path):
    book=Stage55IsolatedSyntheticExecutionBook(db_path=tmp_path/"legacy.db",
                                                account_id="legacy",starting_cents=100000)
    with pytest.raises(ValueError,match="selected signed"):
        SelectedFOReadModel(book)
    with pytest.raises(ValueError,match="read model"):
        DashboardBackendService(VirtualAccount("LEGACY",1000),selected_fo_dashboard=object())


def test_closed_trade_scorecard_actual_replayed_positions(tmp_path):
    close_helpers = runpy.run_path(str(Path(__file__).parent/"test_stage89_synthetic_option_close.py"))
    env = close_helpers["setup"](tmp_path)
    enter, request, close = (close_helpers[k] for k in ("enter","request","close"))
    view = SelectedFOReadModel(env["book"])
    ce = enter(env, "NIFTY")
    pe = enter(env, "BANKNIFTY")
    assert view.snapshot()["closed_trade_scorecard"]["overall"]["completed_trades"] == 0
    close(env, request(env, ce, quantity=25, bid=600, op="partial-ce"))
    assert view.snapshot()["closed_trade_scorecard"]["overall"]["completed_trades"] == 0
    close(env, request(env, ce, bid=600, op="final-ce"))
    close(env, request(env, pe, bid=500, op="final-pe"))
    snap = env["book"].snapshot_local_synthetic_portfolio()
    result = view.snapshot()
    allocation = result["account"]["gross_entry_allocation"]
    for market, debit in allocation["by_underlying"].items():
        assert debit["committed_cents"] == sum(
            o.paid_notional_cents + o.entry_fees_cents for o in snap.orders if o.underlying == market)
        assert debit["remaining_cents"] == allocation["per_underlying_limit_cents"] - debit["committed_cents"]
    score = result["closed_trade_scorecard"]
    overall = score["overall"]
    assert overall["completed_trades"] == 2
    assert overall["wins"] == overall["losses"] == 1
    assert overall["win_rate_pct"] == "50.0000"
    assert overall["net_pnl_cents"] == snap.realized_net_pnl_cents
    assert score["by_option_type"]["CE"]["wins"] == 1
    assert score["by_option_type"]["PE"]["losses"] == 1
    assert score["by_option_type"]["CE"]["closed_trade_profit_factor"] is None
    assert score["by_option_type"]["PE"]["closed_trade_profit_factor"] == "0.0000"
    assert score["by_underlying"]["NIFTY"]["wins"] == 1
    assert score["by_underlying"]["BANKNIFTY"]["losses"] == 1
    assert result["risk"]["journal_realized_risk"]["consecutive_closed_losses"] == 1
    assert score["maximum_marked_equity_drawdown_pct"] is None
    assert score["actual_market_performance_verified"] is False
    assert env["book"].snapshot_local_synthetic_portfolio() == snap
    assert result == SelectedFOReadModel(reopen(env)).snapshot()


def test_empty_and_blocked_scorecard_do_not_invent_performance(tmp_path):
    env = environment(tmp_path)
    view = SelectedFOReadModel(env["book"])
    empty = view.snapshot()["closed_trade_scorecard"]["overall"]
    assert empty["completed_trades"] == 0
    assert empty["net_pnl_cents"] is empty["win_rate_pct"] is None
    assert empty["closed_trade_profit_factor"] is empty["closed_trade_expectancy_cents"] is None
    assert view.snapshot()["live_trading_enabled"] is False
    assert DashboardBackendService(VirtualAccount("LEGACY",1000)).get_selected_fo_status()["closed_trade_scorecard"] is None


@pytest.mark.parametrize("limit,reason",[
    ({"max_drawdown_bps":1},"Journal-derived realized drawdown"),
    ({"max_consecutive_losses":1},"Journal-derived closed loss streak"),
    ({"max_daily_loss_bps":1},"Locally realized session loss"),
])
def test_dashboard_reports_same_local_veto_as_execution_after_restart(tmp_path,limit,reason):
    from nexus_titan.operations.stage76_fo_portfolio_risk_fence import Stage76FOResearchPolicy
    from nexus_titan.operations.isolated_atomic_execution_book import Stage55SyntheticBookBlocked
    from nexus_titan.operations.synthetic_fo_execution import SyntheticFOExecutionGateway
    close_helpers = runpy.run_path(str(Path(__file__).parent/"test_stage89_synthetic_option_close.py"))
    env = close_helpers["setup"](tmp_path,policy=Stage76FOResearchPolicy(**limit))
    initial = SelectedFOReadModel(env["book"]).snapshot()
    assert initial["risk"]["local_realized_or_stop_veto_active"] is False
    assert initial["risk"]["all_other_admission_checks_verified"] is False
    oid = close_helpers["enter"](env)
    close_helpers["close"](env,close_helpers["request"](env,oid,bid=500))
    env["book"] = reopen(env)
    before = env["book"].snapshot_local_synthetic_portfolio()
    view = SelectedFOReadModel(env["book"]).snapshot()
    assert view["risk"]["local_realized_or_stop_veto_active"] is True
    assert any(reason in r for r in view["risk"]["local_realized_or_stop_veto_reasons"])
    assert view["paper_order_actions_enabled"] is False
    op = opening(env,"blocked-bank","BANKNIFTY")
    with pytest.raises(Stage55SyntheticBookBlocked,match=reason):
        SyntheticFOExecutionGateway(env["book"]).apply(op,risk_permit=issue(env,op))
    assert env["book"].snapshot_local_synthetic_portfolio() == before


def test_dashboard_local_stop_never_claims_full_admission(tmp_path):
    env=environment(tmp_path)
    env["book"].set_local_synthetic_kill_switch(active=True,operation_id="stop")
    risk=SelectedFOReadModel(reopen(env)).snapshot()["risk"]
    assert risk["local_realized_or_stop_veto_active"] is True
    assert risk["local_realized_or_stop_veto_reasons"] == ["Local kill switch active"]
    assert risk["all_other_admission_checks_verified"] is False


def test_dashboard_rejects_corrupt_realized_metrics(tmp_path,monkeypatch):
    env=environment(tmp_path)
    snap=env["book"].snapshot_local_synthetic_portfolio()
    bad=replace(snap,realized_risk=replace(snap.realized_risk,current_drawdown_bps=1,maximum_drawdown_bps=0))
    monkeypatch.setattr(env["book"],"snapshot_local_synthetic_portfolio",lambda:bad)
    assert SelectedFOReadModel(env["book"]).snapshot()["status"] == "BLOCKED_LOCAL_EVIDENCE"
