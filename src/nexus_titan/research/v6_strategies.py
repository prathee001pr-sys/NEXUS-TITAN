"""Modular trading strategy implementations for NEXUS-TITAN research."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Callable, Protocol

from nexus_titan.research.indicators import (
    atr,
    bollinger_bands,
    ema,
    macd,
    rsi,
    sma,
)


class Strategy(Protocol):
    """Protocol for all NEXUS-TITAN research strategies."""

    name: str

    def get_signal(self, index: int, candles: Sequence[Mapping[str, object]]) -> int:
        """Return 1 for BUY, -1 for SELL, 0 for HOLD at given candle index."""
        ...


def _crossover_signal(fast, slow):
    def at(i):
        if None in (fast[i - 1], slow[i - 1], fast[i], slow[i]):
            return 0
        if fast[i - 1] <= slow[i - 1] and fast[i] > slow[i]:
            return 1
        if fast[i - 1] >= slow[i - 1] and fast[i] < slow[i]:
            return -1
        return 0
    return at


class _BuiltinStrategy:
    """Evaluate the same causal rule on one visible prefix or one backtest partition."""

    def get_signal(self, index: int, candles: Sequence[Mapping[str, object]]) -> int:
        if index < self.warmup:
            return 0
        return self._prepare(candles[:index + 1])(index)


@dataclass(frozen=True)
class SMACrossoverStrategy(_BuiltinStrategy):
    """Simple Moving Average Crossover Strategy."""

    fast_period: int = 5
    slow_period: int = 20
    name: str = "SMA Crossover"

    @property
    def warmup(self):
        return self.slow_period

    def _prepare(self, candles):
        closes = [c["close"] for c in candles]
        fast = sma(closes, self.fast_period)
        slow = sma(closes, self.slow_period)

        return _crossover_signal(fast, slow)


@dataclass(frozen=True)
class EMACrossoverStrategy(_BuiltinStrategy):
    """Exponential Moving Average Crossover Strategy."""

    fast_period: int = 9
    slow_period: int = 21
    name: str = "EMA Crossover"

    @property
    def warmup(self):
        return self.slow_period

    def _prepare(self, candles):
        closes = [c["close"] for c in candles]
        fast = ema(closes, self.fast_period)
        slow = ema(closes, self.slow_period)

        return _crossover_signal(fast, slow)


@dataclass(frozen=True)
class RSIMeanReversionStrategy(_BuiltinStrategy):
    """RSI Mean-Reversion Strategy: Buy when crossing above oversold, exit when above overbought."""

    period: int = 14
    oversold: float = 30.0
    overbought: float = 70.0
    name: str = "RSI Mean Reversion"

    @property
    def warmup(self):
        return self.period + 1

    def _prepare(self, candles):
        closes = [c["close"] for c in candles]
        rsi_values = rsi(closes, self.period)

        def at(i):
            curr_rsi = rsi_values[i]
            prev_rsi = rsi_values[i - 1]

            if curr_rsi is None or prev_rsi is None:
                return 0

            if prev_rsi <= self.oversold and curr_rsi > self.oversold:
                return 1
            if prev_rsi < self.overbought and curr_rsi >= self.overbought:
                return -1
            return 0

        return at


@dataclass(frozen=True)
class RSIMomentumStrategy(_BuiltinStrategy):
    """RSI Midline Momentum Strategy: Buy when crossing above 50, exit when falling below 50."""

    period: int = 14
    midline: float = 50.0
    name: str = "RSI Momentum"

    @property
    def warmup(self):
        return self.period + 1

    def _prepare(self, candles):
        closes = [c["close"] for c in candles]
        rsi_values = rsi(closes, self.period)

        def at(i):
            curr_rsi = rsi_values[i]
            prev_rsi = rsi_values[i - 1]

            if curr_rsi is None or prev_rsi is None:
                return 0

            if prev_rsi <= self.midline and curr_rsi > self.midline:
                return 1
            if prev_rsi >= self.midline and curr_rsi < self.midline:
                return -1
            return 0

        return at


@dataclass(frozen=True)
class MACDTrendStrategy(_BuiltinStrategy):
    """MACD Line vs Signal Line crossover strategy."""

    fast_period: int = 12
    slow_period: int = 26
    signal_period: int = 9
    name: str = "MACD Trend"

    @property
    def warmup(self):
        return self.slow_period + self.signal_period

    def _prepare(self, candles):
        closes = [c["close"] for c in candles]
        macd_line, sig_line, _ = macd(
            closes, self.fast_period, self.slow_period, self.signal_period
        )

        return _crossover_signal(macd_line, sig_line)


@dataclass(frozen=True)
class BollingerBreakoutStrategy(_BuiltinStrategy):
    """Bollinger Bands Breakout Strategy."""

    period: int = 20
    num_std: float = 2.0
    name: str = "Bollinger Breakout"

    @property
    def warmup(self):
        return self.period

    def _prepare(self, candles):
        closes = [c["close"] for c in candles]
        upper, middle, lower = bollinger_bands(closes, self.period, self.num_std)

        def at(i):
            curr_close = closes[i]
            prev_close = closes[i - 1]
            curr_upper = upper[i]
            curr_middle = middle[i]

            if None in (curr_upper, curr_middle):
                return 0

            if prev_close <= upper[i - 1] and curr_close > curr_upper:
                return 1
            if curr_close < curr_middle:
                return -1
            return 0

        return at


@dataclass(frozen=True)
class ATRChannelTrendStrategy(_BuiltinStrategy):
    """Volatility-Adjusted Keltner/ATR Channel Breakout Strategy."""

    ema_period: int = 15
    atr_period: int = 10
    atr_multiplier: float = 1.2
    name: str = "ATR Volatility Channel"

    @property
    def warmup(self):
        return max(self.ema_period, self.atr_period + 1)

    def _prepare(self, candles):
        closes = [c["close"] for c in candles]
        highs = [c["high"] for c in candles]
        lows = [c["low"] for c in candles]
        mid_ema = ema(closes, self.ema_period)
        atr_vals = atr(highs, lows, closes, self.atr_period)

        def at(i):
            curr_ema, prev_ema = mid_ema[i], mid_ema[i - 1]
            curr_atr, prev_atr = atr_vals[i], atr_vals[i - 1]
            if None in (curr_ema, prev_ema, curr_atr, prev_atr):
                return 0
            upper_band = curr_ema + self.atr_multiplier * curr_atr
            prev_upper = prev_ema + self.atr_multiplier * prev_atr
            if closes[i - 1] <= prev_upper and closes[i] > upper_band:
                return 1
            if closes[i] < curr_ema:
                return -1
            return 0

        return at


@dataclass(frozen=True)
class RegimeAdaptiveCompositeStrategy(_BuiltinStrategy):
    """Multi-Indicator Regime-Adaptive Strategy combining Trend (EMA), Momentum (RSI), and Volatility (ATR)."""

    fast_ema: int = 8
    slow_ema: int = 21
    rsi_period: int = 14
    name: str = "Regime Adaptive Composite"

    @property
    def warmup(self):
        return max(self.slow_ema, self.rsi_period + 1)

    def _prepare(self, candles):
        closes = [c["close"] for c in candles]
        fast = ema(closes, self.fast_ema)
        slow = ema(closes, self.slow_ema)
        rsi_vals = rsi(closes, self.rsi_period)

        def at(i):
            if None in (fast[i], slow[i], rsi_vals[i], rsi_vals[i - 1]):
                return 0
            in_uptrend = fast[i] > slow[i]
            # Enter on RSI momentum push in uptrend or deep oversold bounce
            if (in_uptrend and rsi_vals[i - 1] <= 52.0 and rsi_vals[i] > 52.0) or (
                rsi_vals[i - 1] <= 32.0 and rsi_vals[i] > 32.0
            ):
                return 1
            # Exit on trend breakdown or overbought exhaustion
            if (fast[i] < slow[i] and rsi_vals[i] < 48.0) or rsi_vals[i] >= 72.0:
                return -1
            return 0

        return at


AVAILABLE_STRATEGIES: dict[str, Callable[[], Strategy]] = {
    "sma": lambda: SMACrossoverStrategy(),
    "ema": lambda: EMACrossoverStrategy(),
    "rsi": lambda: RSIMeanReversionStrategy(),
    "rsi_momentum": lambda: RSIMomentumStrategy(),
    "macd": lambda: MACDTrendStrategy(),
    "bollinger": lambda: BollingerBreakoutStrategy(),
    "atr_channel": lambda: ATRChannelTrendStrategy(),
    "regime_adaptive": lambda: RegimeAdaptiveCompositeStrategy(),
}


_BUILTIN_TYPES = (SMACrossoverStrategy, EMACrossoverStrategy, RSIMeanReversionStrategy,
                  RSIMomentumStrategy, MACDTrendStrategy, BollingerBreakoutStrategy,
                  ATRChannelTrendStrategy, RegimeAdaptiveCompositeStrategy)


def prepare_backtest_signal(signal, candles):
    """Only known built-ins can precompute trailing indicators on a validated partition."""
    from types import MethodType

    if (type(signal) is MethodType and type(signal.__self__) in _BUILTIN_TYPES
            and signal.__func__ is _BuiltinStrategy.get_signal):
        strategy = signal.__self__
        if len(candles) <= strategy.warmup:
            return lambda index: 0
        at = strategy._prepare(candles)
        return lambda index: 0 if index < strategy.warmup else at(index)
    return None
