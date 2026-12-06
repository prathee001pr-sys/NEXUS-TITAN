"""Bounded historical decision alternatives using the existing F&O backtester."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re

from .engine import LearningRecord, LearningStore
from .research_campaign import _normalize, _digest, _json, _number, _evaluator_fingerprint
from nexus_titan.research.backtest import run_backtest


def review_decision_alternatives(store: LearningStore, candles, *, data_sha256: str,
                                 contract_id: str, instrument_type: str,
                                 decision_index: int, horizon_bars: int,
                                 starting_capital: float, instrument_lot_size: int,
                                 stop_loss_pct: float, fee_per_side: float = 20,
                                 slippage_per_side: float = 2, spread_bps: float = 0,
                                 initial_margin_pct: float = 20):
    """Compare a fixed historical decision against abstention, not select a trade.

    Independent hypothetical accounts share identical costs and risk assumptions.
    One entry decision uses the preceding close and the next open; any remaining
    position is closed at the horizon's final close by the existing simulator.
    No actual market fill, causal inference or permission is implied.
    """
    data = _normalize(candles)
    if type(data_sha256) is not str or _digest(data) != data_sha256:
        raise ValueError("Decision review candle digest mismatch")
    if (type(contract_id) is not str or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", contract_id)
            or instrument_type not in ("FUTURES", "OPTIONS")
            or type(decision_index) is not int or not 0 <= decision_index < len(data)-1
            or type(horizon_bars) is not int or not 1 <= horizon_bars <= 100
            or decision_index + horizon_bars >= len(data)
            or type(instrument_lot_size) is not int or not 1 <= instrument_lot_size <= 100000):
        raise ValueError("Invalid bounded decision review scope")
    options = {
        "starting_capital": _number(starting_capital, 1, 1e12),
        "instrument_lot_size": instrument_lot_size,
        "instrument_type": instrument_type,
        "stop_loss_pct": _number(stop_loss_pct, 0.01, 99.99),
        "fee_per_side": _number(fee_per_side, 0, 1e6),
        "slippage_per_side": _number(slippage_per_side, 0, 1e6),
        "spread_bps": _number(spread_bps, 0, 10000),
        "initial_margin_pct": _number(initial_margin_pct, 1, 100),
        "sizing_mode": "capital_risk", "risk_per_trade_pct": 1.0,
        "use_indian_statutory_costs": True, "instrument_symbol": contract_id,
    }
    scope = {
        "schema": "titan.evolve.fo-decision-alternatives.v1",
        "data_sha256": data_sha256, "contract_id": contract_id,
        "decision_index": decision_index, "horizon_bars": horizon_bars,
        "decision_timestamp": data[decision_index]["timestamp"],
        "horizon_end_timestamp": data[decision_index+horizon_bars]["timestamp"],
        "options": options, "evaluator_sha256": _evaluator_fingerprint(),
        "reviewer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    identity = "fo-decision-review:" + _digest(scope)
    segment = data[decision_index:decision_index+horizon_bars+1]
    scenarios = [("ABSTAIN", 0), ("LONG", 1)]
    if instrument_type == "FUTURES":
        scenarios.append(("SHORT", -1))
    results = {}
    for name, action in scenarios:
        simulated = run_backtest(
            segment, signal=lambda index, _history: action if index == 0 else 0,
            allow_short=name == "SHORT", **options)
        results[name] = {
            "status": ("ABSTAINED" if action == 0 else
                       "SIMULATED_CLOSED_TRADE" if simulated.total_trades else "NO_SIMULATED_TRADE"),
            "net_pnl": simulated.net_profit, "fees": simulated.total_fees,
            "return_pct": simulated.return_percent, "max_drawdown_pct": simulated.max_drawdown_percent,
            "closed_trades": simulated.total_trades,
            "risk_rejections": simulated.rejected_for_risk_count,
            "net_pnl_minus_abstention": simulated.net_profit - results.get("ABSTAIN", {}).get("net_pnl", 0),
        }
    body = {
        "scope": scope, "alternatives": results,
        "disposition": "RETROSPECTIVE_DIAGNOSTIC_ONLY",
        "independent_test_verified": False, "strategy_promotion_authorized": False,
        "paper_order_authorized": False, "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
        "limitations": "OHLCV approximation; operator-selected historical window; no quote liquidity or actual fills.",
    }
    record = LearningRecord(identity, "fo-decision-alternatives", _json(body), _digest(body),
                            datetime.now(timezone.utc).isoformat(), 0.0,
                            "Retrospective cost-adjusted alternatives; no independent evidence.",
                            ("research-only", contract_id))
    added = store.add_learnings_once([record])
    return {**body, "record_id": identity, "added": bool(added)}
