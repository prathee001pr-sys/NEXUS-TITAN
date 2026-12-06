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


@pytest.mark.parametrize("key", tuple(exp.AVAILABLE_STRATEGIES))
def test_prepared_replay_matches_every_visible_prefix_and_accounting(key):
    from nexus_titan.research.backtest import run_backtest
    from nexus_titan.research.v6_strategies import prepare_backtest_signal

    strategy = exp.AVAILABLE_STRATEGIES[key]()
    bars = []
    for i in range(125):
        close = 100 + 7 * math.sin(i / 4)
        opening = close + math.cos(i / 3)
        bars.append(dict(open=opening, high=max(opening, close)+2, low=min(opening, close)-2,
                         close=close, volume=500, timestamp=str(i)))
    prepared = prepare_backtest_signal(strategy.get_signal, bars)
    reference = lambda i, visible: strategy.get_signal(i, visible)
    assert [prepared(i) for i in range(len(bars))] == [
        reference(i, bars[:i+1]) for i in range(len(bars))]
    changed = bars[:85] + [dict(row, high=999, close=990) for row in bars[85:]]
    perturbed = prepare_backtest_signal(strategy.get_signal, changed)
    assert [perturbed(i) for i in range(85)] == [prepared(i) for i in range(85)]
    for capital in (200, 100_000):
        options = dict(starting_capital=capital, slippage_per_side=.75, fee_per_side=12,
                       spread_bps=12, stop_loss_pct=1.5, target_pct=2.5, instrument_lot_size=5,
                       instrument_type="FUTURES", sizing_mode="capital_risk",
                       use_indian_statutory_costs=True, allow_short=True)
        assert run_backtest(bars, signal=strategy.get_signal, **options) == run_backtest(
            bars, signal=reference, **options)
