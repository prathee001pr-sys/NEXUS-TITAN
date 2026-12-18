"""Supervised AI multi-agent intelligence and deterministic veto framework."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import math
from typing import Any

from nexus_titan.research.indicators import atr, sma
from nexus_titan.risk.portfolio_risk import InstrumentSpec, PortfolioRiskManager, PreTradeRiskResult


@dataclass(frozen=True)
class AgentAssessment:
    agent_id: str
    decision: str
    confidence: float
    evidence: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    regime: str | None = None
    confidence_basis: str = "RULE_SCORE"
    directional_efficiency: float | None = None
    atr_percent: float | None = None


def _candle_time(value):
    if type(value) is int or (type(value) is str and value.isascii() and value.isdecimal()):
        return int(value)
    if type(value) is str and len(value) <= 48:
        value = datetime.fromisoformat(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.utcoffset() is not None else value
    raise ValueError("invalid candle time")


class MarketAnalystAgent:
    """Analyze market regime, trend, and volatility from supplied candles."""

    def analyze(self, candles: list[dict[str, float]]) -> AgentAssessment:
        if len(candles) < 20:
            return AgentAssessment("MARKET_ANALYST", "HOLD", 0.5,
                                   "Insufficient candles (<20) to classify market regime.")
        try:
            stamps = [candle.get("timestamp") for candle in candles]
            if any(value is not None for value in stamps):
                ordered = [_candle_time(value) for value in stamps]
                if any(before >= after for before, after in zip(ordered, ordered[1:])):
                    raise ValueError("candle times must increase")
            for candle in candles:
                low, high, close = (candle[k] for k in ("low", "high", "close"))
                prices = (low, high, close, candle.get("open", close))
                if (any(type(p) not in (float, int) or not math.isfinite(p) for p in prices)
                        or not (0 < low <= close <= high and low <= prices[3] <= high)):
                    raise ValueError("invalid price")
                if "volume" in candle:
                    volume = candle["volume"]
                    if type(volume) not in (float, int) or not math.isfinite(volume) or volume < 0:
                        raise ValueError("invalid volume")
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            return AgentAssessment("MARKET_ANALYST", "HOLD", 0.0, "Invalid candle evidence.")
        closes = [c["close"] for c in candles]
        highs = [c["high"] for c in candles]
        lows = [c["low"] for c in candles]
        sma20 = sma(closes, 20)[-1]
        atr14 = atr(highs, lows, closes, 14)[-1]
        current_close = closes[-1]
        if sma20 is None or atr14 is None:
            return AgentAssessment("MARKET_ANALYST", "HOLD", 0.5,
                                   "Indicator calculation returned None.")
        volatility_pct = (atr14 / current_close) * 100
        if not all(math.isfinite(v) for v in (sma20, volatility_pct)):
            return AgentAssessment("MARKET_ANALYST", "HOLD", 0.0, "Nonfinite indicators.")
        if math.isclose(current_close, sma20, rel_tol=1e-12):
            return AgentAssessment("MARKET_ANALYST", "HOLD", 0.0, "No directional separation from SMA20.")
        is_uptrend = current_close > sma20
        window = closes[-20:]
        displacement = window[-1] - window[0]
        path_length = sum(abs(right - left) for left, right in zip(window, window[1:]))
        efficiency = abs(displacement) / path_length if path_length else 0.0
        if efficiency < 0.25 or (displacement > 0) != is_uptrend:
            return AgentAssessment("MARKET_ANALYST", "HOLD", 0.0,
                                   "Twenty-bar direction is weak or conflicts with SMA20.",
                                   regime="RANGING", directional_efficiency=efficiency,
                                   atr_percent=volatility_pct)
        regime = "BULL_TREND" if is_uptrend else "BEAR_TREND"
        regime += "_HIGH_VOL" if volatility_pct > 1.5 else "_NORMAL_VOL"
        decision = "BUY" if is_uptrend else "SELL"
        confidence = min(0.9, 0.6 + (0.1 if volatility_pct < 2.0 else 0.0))
        return AgentAssessment(
            "MARKET_ANALYST", decision, confidence,
            f"Regime: {regime} | Close: {current_close:.2f} vs SMA20: {sma20:.2f} | ATR%: {volatility_pct:.2f}%",
            regime=regime, directional_efficiency=efficiency, atr_percent=volatility_pct,
        )

    @staticmethod
    def research_confirmation(assessment: AgentAssessment, previous_move: float,
                              rolling_score: float) -> tuple[str, float]:
        """Offline challenger. Withhold the first opposing move on a persistent path."""
        if (assessment.decision not in ('BUY', 'SELL') or not math.isfinite(previous_move)
                or not .5 <= rolling_score <= 1):
            return 'HOLD', .5
        efficiency = assessment.directional_efficiency
        if efficiency is None or not 0 <= efficiency <= 1:
            return 'HOLD', .5
        if efficiency >= .75:
            sign = 1 if assessment.decision == 'BUY' else -1
            if sign * previous_move < 0:
                return 'HOLD', .5
            return assessment.decision, rolling_score
        # Keep noisy calls observable while shrinking excess confidence.
        return assessment.decision, .5 + efficiency * (rolling_score - .5)

    @staticmethod
    def research_calibration(action: str, efficiency: float, resolved: tuple[bool, ...]) -> float:
        """Offline confidence on confirmed calls only. Never reverse weak signals."""
        if (action not in ('BUY', 'SELL') or not 0 <= efficiency <= 1 or len(resolved) > 60
                or any(type(hit) is not bool for hit in resolved)):
            return .5
        n = len(resolved)
        if not n:
            return .5
        # Beta(1,1) prediction on coherent paths. Else allow excess confidence
        # only to the extent that prior successes exceed sampling noise.
        edge = max(0, 2 * sum(resolved) - n)
        score = edge / (2 * (n + 2))
        if efficiency < .75:
            score *= efficiency * max(0., 1 - n / max(1, edge * edge))
        return .5 + score

    @staticmethod
    def research_session_rule(days, *, cost_bps):
        """Fit one offline context using only closed sessions, never today's result.

        Require positive average net edge even with the best session removed.
        Fit correctness separately from net returns. Evidence cannot flip a call.
        """
        calls = sum(len(rows) for rows in days)
        outcomes = [correct for rows in days for _, correct in rows if correct is not None]
        margins = [math.fsum(gross - cost_bps for gross, _ in rows)/len(rows) for rows in days if rows]
        strongest_removed = ((math.fsum(margins) - max(margins))/(len(margins)-1)
                             if len(margins) > 1 else None)
        score = (5 + sum(outcomes))/(10 + len(outcomes))
        supported = len(margins) >= 5 and len(outcomes) >= 30
        return dict(sessions=len(margins), calls=calls, nonflat=len(outcomes),
                    lower_sensitivity_bps=strongest_removed, confidence=max(.5, score),
                    admit=supported and score > .5 and strongest_removed > 0)


class DeterministicRiskVetoAgent:
    """Authoritative deterministic veto agent. An LLM cannot override this veto."""

    def __init__(self, risk_manager: PortfolioRiskManager | None = None):
        self.risk_manager = risk_manager or PortfolioRiskManager()

    def evaluate(
        self, capital: float, current_exposure: float, open_positions: int,
        daily_loss_pct: float, consecutive_losses: int, entry_price: float,
        stop_price: float, spec: InstrumentSpec | None = None, *, current_drawdown_pct: float = 0.0,
    ) -> tuple[AgentAssessment, PreTradeRiskResult]:
        result = self.risk_manager.evaluate_order(
            capital=capital, current_exposure=current_exposure,
            current_open_positions=open_positions,
            realized_daily_loss_pct=daily_loss_pct, consecutive_losses=consecutive_losses,
            entry_price=entry_price, stop_price=stop_price, spec=spec, current_drawdown_pct=current_drawdown_pct,
        )
        assessment = AgentAssessment(
            "DETERMINISTIC_RISK_VETO", "BUY" if result.approved else "VETO", 1.0,
            f"Veto status: {not result.approved} | Reason: {result.reason}",
        )
        return assessment, result


class MarketDigitalTwin:
    """Replayable market-state model for deterministic scenario and stress testing."""

    def run_stress_test(self, base_candles: list[dict[str, float]],
                        scenario: str = "FLASH_CRASH") -> list[dict[str, float]]:
        stressed = [dict(c) for c in base_candles]
        if not stressed:
            return stressed
        last = stressed[-1]
        if scenario == "FLASH_CRASH":
            crash_open = last["close"] * 0.95
            stressed.append({
                "open": crash_open,
                "high": last["close"], "low": crash_open * 0.97,
                "close": crash_open * 0.98, "volume": last["volume"] * 4.0,
            })
        elif scenario == "VOLATILITY_SPIKE":
            stressed.append({
                "open": last["close"],
                "high": last["close"] * 1.04, "low": last["close"] * 0.96,
                "close": last["close"] * 1.01, "volume": last["volume"] * 3.0,
            })
        else:
            raise ValueError(f"Unsupported stress scenario: {scenario}")
        if last.get("timestamp") is not None:
            stamp = _candle_time(last["timestamp"])
            stressed[-1]["timestamp"] = (str(stamp + 1) if type(stamp) is int else
                                          (stamp + timedelta(minutes=1)).isoformat())
        return stressed


class MetaAgentCoordinator:
    """Supervised meta-agent orchestration with an immutable deterministic risk veto."""

    def __init__(self):
        self.analyst = MarketAnalystAgent()
        self.veto_agent = DeterministicRiskVetoAgent()
        self.digital_twin = MarketDigitalTwin()

    def process_cycle(
        self, candles: list[dict[str, float]], capital: float,
        current_exposure: float, open_positions: int, daily_loss_pct: float,
        consecutive_losses: int, stop_price: float,
        spec: InstrumentSpec | None = None, *, current_drawdown_pct: float = 0.0,
    ) -> dict[str, Any]:
        market_assessment = self.analyst.analyze(candles)
        if market_assessment.decision != "BUY":
            return {
                "action": "HOLD",
                "reason": f"Analyst proposed {market_assessment.decision}: {market_assessment.evidence}",
                "vetoed": False, "analyst_assessment": market_assessment,
            }
        entry_price = candles[-1]["close"]
        veto_assessment, risk_result = self.veto_agent.evaluate(
            capital=capital, current_exposure=current_exposure, open_positions=open_positions,
            daily_loss_pct=daily_loss_pct, consecutive_losses=consecutive_losses,
            entry_price=entry_price, stop_price=stop_price, spec=spec, current_drawdown_pct=current_drawdown_pct,
        )
        if not risk_result.approved:
            return {
                "action": "VETO", "reason": f"Trade blocked by Risk Veto: {risk_result.reason}",
                "vetoed": True, "risk_result": risk_result,
                "analyst_assessment": market_assessment, "veto_assessment": veto_assessment,
            }
        return {
            "action": "BUY", "quantity": risk_result.quantity,
            "entry_price": risk_result.effective_entry, "stop_price": risk_result.effective_stop,
            "risk_amount": risk_result.risk_amount,
            "reason": "All agent checks passed and trade approved by Risk Veto.",
            "vetoed": False, "risk_result": risk_result,
            "analyst_assessment": market_assessment,
        }
