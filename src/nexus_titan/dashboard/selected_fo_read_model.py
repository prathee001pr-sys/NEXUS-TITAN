"""Read-only selected F&O account projection for the existing dashboard.

No new accounts, marks, orders, risk permits or network interfaces are created.
The selected synthetic journal is deliberately separate from the legacy account.
"""
from __future__ import annotations

from dataclasses import asdict
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext

from nexus_titan.operations.isolated_atomic_execution_book import (
    Stage55IsolatedSyntheticExecutionBook, Stage83LocalSyntheticLedgerSnapshot, SyntheticFORealizedRisk,
)
from nexus_titan.operations.stage96_accounting_review import reconcile_fo_snapshot


def _base(status):
    return {
        "schema":"titan.dashboard.selected-fo.v1",
        "status":status,"market":"INDIAN_FO","currency":"INR",
        "source":"SELECTED_SYNTHETIC_SQLITE_ONLY",
        "journal_revision":None,"account":None,"risk":None,"closed_order_diagnostics":None,
        "closed_trade_scorecard":None,
        "combined_legacy_account_cash_cents":None,
        "global_capital_authority_verified":False,
        "global_risk_veto_verified":False,
        "real_market_data_verified":False,
        "paper_order_actions_enabled":False,
        "live_trading_enabled":False,
        "broker_connected":False,"broker_orders_transmitted":0,
        "production_ready":False,
    }


def _ratio(numerator, denominator):
    if not denominator:
        return None
    with localcontext(Context(prec=40, rounding=ROUND_HALF_UP)):
        return format(Decimal(numerator) / denominator, ".4f")


def _closed_scorecard(orders):
    # Fully closed parent positions only. Partial exits are reflected in the
    # ledger's realized P&L but are not completed trades in this scorecard.
    pnls = [o.realized_net_pnl_cents for o in orders]
    gains = sum(v for v in pnls if v > 0)
    losses = -sum(v for v in pnls if v < 0)
    count = len(pnls)
    wins = sum(v > 0 for v in pnls)
    return {"completed_trades":count,"wins":wins,"losses":sum(v < 0 for v in pnls),
            "breakeven":sum(v == 0 for v in pnls),
            "net_pnl_cents":sum(pnls) if count else None,
            "winning_net_pnl_cents":gains,"losing_net_pnl_abs_cents":losses,
            "win_rate_pct":_ratio(wins*100,count),
            "closed_trade_profit_factor":_ratio(gains,losses),
            "closed_trade_expectancy_cents":_ratio(sum(pnls),count),
            "actual_market_performance_verified":False}


class SelectedFOReadModel:
    """Expose only whitelisted aggregates from one replay-checked snapshot."""

    def __init__(self,book):
        if (type(book) is not Stage55IsolatedSyntheticExecutionBook
                or book.selected_fo_boundary_sha256 is None):
            raise ValueError("Explicit selected signed synthetic F&O account required")
        self._book=book

    def snapshot(self):
        try:
            s=self._book.snapshot_local_synthetic_portfolio()
            if (type(s) is not Stage83LocalSyntheticLedgerSnapshot
                    or s.local_integrity_verified is not True
                    or any(getattr(s,k) is not False for k in (
                        "cross_ledger_authority_verified","real_market_data_authenticated",
                        "paper_order_authorized","live_trading_enabled"))
                    or type(s.broker_orders_transmitted) is not int
                    or s.broker_orders_transmitted!=0
                    or type(s.kill_switch_active) is not bool
                    or type(s.realized_risk) is not SyntheticFORealizedRisk
                    or any(row.underlying not in ("NIFTY", "BANKNIFTY") for row in s.orders)
                    or any(type(v) is not int or not 0<=v<=10**18 for v in (
                        s.cash_cents,s.reserved_cents,s.available_cents,
                        s.gross_entry_commitment_cents,s.risk_revision))
                    or s.available_cents+s.reserved_cents!=s.cash_cents
                    or sum(o.open_hold_cents for o in s.orders)!=s.reserved_cents
                    or s.gross_entry_commitment_cents!=(
                        s.paid_notional_cents+s.entry_fees_cents+s.reserved_cents)):
                raise ValueError("Selected account scope or reservation mismatch")
            review=reconcile_fo_snapshot(s)
            result=_base("LOCAL_SYNTHETIC_STOPPED" if s.kill_switch_active else
                         "LOCAL_SYNTHETIC_REVIEW_ONLY")
            result["journal_revision"]=review.journal_revision
            result["account"]={
                "initial_cents":review.initial_cents,
                "cash_cents":review.cash_cents,
                "reserved_cents":s.reserved_cents,
                "available_cents":s.available_cents,
                "gross_entry_commitment_cents":s.gross_entry_commitment_cents,
                "remaining_cost_basis_cents":review.remaining_cost_basis_cents,
                "realized_net_pnl_cents":review.realized_net_pnl_cents,
                "paid_fees_cents":review.total_paid_execution_fees_cents,
                "open_positions":review.position_count,
                "closed_positions":review.closed_position_count,
                "synthetic_equity_cents":review.synthetic_equity_cents,
                "unrealized_net_pnl_cents":review.unrealized_net_pnl_cents,
            }
            portfolio_limit, underlying_limit = self._book.selected_fo_debit_limits()
            debits = {"NIFTY": 0, "BANKNIFTY": 0}
            for order in s.orders:
                parts = (order.paid_notional_cents, order.entry_fees_cents, order.open_hold_cents)
                if any(type(value) is not int or value < 0 for value in parts):
                    raise ValueError("Invalid selected entry debit")
                debits[order.underlying] += sum(parts)
            if (sum(debits.values()) != s.gross_entry_commitment_cents
                    or s.gross_entry_commitment_cents > portfolio_limit
                    or any(debit > underlying_limit for debit in debits.values())):
                raise ValueError("Selected account allocation mismatch")
            result["account"]["gross_entry_allocation"] = {
                "portfolio_limit_cents": portfolio_limit,
                "portfolio_remaining_cents": portfolio_limit - s.gross_entry_commitment_cents,
                "per_underlying_limit_cents": underlying_limit,
                "by_underlying": {
                    market: {"committed_cents": debit, "remaining_cents": underlying_limit - debit}
                    for market, debit in debits.items()
                },
            }
            closed = [o for o in s.orders if o.filled_quantity and not o.open_quantity and not o.open_hold_cents]
            result["closed_order_diagnostics"] = {
                "closed_orders": len(closed),
                "net_losses": sum(o.realized_net_pnl_cents < 0 for o in closed),
                "fees_turned_gain_into_loss": sum(o.realized_gross_pnl_cents > 0 > o.realized_net_pnl_cents
                                                  for o in closed),
            }
            result["closed_trade_scorecard"]={
                "scope":"SELECTED_LOCAL_SYNTHETIC_CLOSED_PARENT_POSITIONS_ONLY",
                "overall":_closed_scorecard(closed),
                "by_option_type":{kind:_closed_scorecard([o for o in closed if o.option_type==kind])
                                  for kind in ("CE","PE")},
                "by_underlying": {market: _closed_scorecard([o for o in closed if o.underlying == market])
                                  for market in ("NIFTY", "BANKNIFTY")},
                "maximum_realized_drawdown_bps": s.realized_risk.maximum_drawdown_bps,
                # A snapshot does not contain a complete marked equity path.
                "maximum_marked_equity_drawdown_pct":None,
                "actual_market_performance_verified":False,
            }
            realized_reasons = self._book.selected_fo_realized_veto_reasons(s.realized_risk)
            reasons = (("Local kill switch active",) if s.kill_switch_active else ()) + realized_reasons
            result["risk"]={"kill_switch_active":s.kill_switch_active,
                            "local_realized_or_stop_veto_active":bool(reasons),
                            "local_realized_or_stop_veto_reasons":list(reasons),
                            "all_other_admission_checks_verified":False,
                            "risk_revision":s.risk_revision,
                            "journal_realized_risk":asdict(s.realized_risk),
                            "local_journal_integrity_verified":True}
            return result
        except Exception:
            # Do not return stale balances, raw exception, paths or order IDs.
            return _base("BLOCKED_LOCAL_EVIDENCE")


def unattached_selected_fo():
    return _base("NOT_ATTACHED")
