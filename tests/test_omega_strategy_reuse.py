"""Synthetic parity tests for reusing stateless strategy evaluators."""
import math

import pytest

from nexus_titan.self_improvement import experimentation as exp
from nexus_titan.research.v6_validation import rolling_walk_forward_validation


@pytest.mark.parametrize("key", tuple(exp.AVAILABLE_STRATEGIES))
def test_frozen_strategy_reuse_preserves_walk_forward_evidence(monkeypatch, key):
    factory = exp.AVAILABLE_STRATEGIES[key]
    candles = []
    for i in range(180):
        price = 100 + i * 0.03 + 8 * math.sin(i / 5)
        candles.append({"open": price, "close": price, "high": price + 1,
                        "low": price - 1, "volume": 1000})
    legacy_calls = 0

    def legacy_signal(index, data):
        nonlocal legacy_calls
        legacy_calls += 1
        return factory().get_signal(index, data)

    legacy_results, legacy_report = rolling_walk_forward_validation(
        candles, lambda _train: legacy_signal, num_folds=3, min_trades_gate=1,
        starting_capital=100000, fee_per_side=20, slippage_per_side=2,
        use_indian_statutory_costs=True, instrument_type="FUTURES",
        sizing_mode="capital_risk", risk_per_trade_pct=1, stop_loss_pct=2,
        instrument_lot_size=1)
    calls = 0

    def counted():
        nonlocal calls
        calls += 1
        return factory()

    monkeypatch.setitem(exp.AVAILABLE_STRATEGIES, key, counted)
    actual = exp.StrategyExperimentRunner._evaluate(
        key, candles, 3, 100000, 20, 2, instrument_type="FUTURES",
        sizing_mode="capital_risk", risk_per_trade_pct=1, stop_loss_pct=2,
        instrument_lot_size=1)
    assert calls == 1 and legacy_calls > 100
    assert actual.compounded_oos_return_pct == legacy_report.compounded_oos_return_pct
    assert actual.total_oos_trades == legacy_report.total_oos_trades
    assert actual.validation_verdict == legacy_report.confidence_verdict
    assert actual.fold_returns_pct == tuple(row.out_of_sample_return_pct for row in legacy_report.folds)
    assert actual.worst_fold_drawdown_pct == max(row.max_drawdown_percent for row in legacy_results)
