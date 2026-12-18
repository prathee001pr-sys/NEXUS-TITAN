from datetime import datetime, timedelta, timezone
import unittest

from nexus_titan.ai_agents.agent_system import (
    DeterministicRiskVetoAgent,
    MarketAnalystAgent,
    MarketDigitalTwin,
    MetaAgentCoordinator,
)
from nexus_titan.risk.portfolio_risk import PortfolioRiskConfig, PortfolioRiskManager


class AIAgentSystemTests(unittest.TestCase):
    def setUp(self):
        self.candles = [
            {"timestamp": str(i), "open": 100.0 + i, "high": 102.0 + i,
             "low": 99.0 + i, "close": 101.0 + i, "volume": 1000.0}
            for i in range(25)
        ]
        self.coordinator = MetaAgentCoordinator()

    def test_analyst_agent_identifies_bull_regime(self):
        assessment = MarketAnalystAgent().analyze(self.candles)
        self.assertEqual(assessment.agent_id, "MARKET_ANALYST")
        self.assertEqual(assessment.decision, "BUY")
        self.assertGreater(assessment.confidence, 0.5)

    def test_deterministic_risk_veto_cannot_be_bypassed(self):
        risk_mgr = PortfolioRiskManager(PortfolioRiskConfig(daily_loss_limit_pct=2.0))
        assessment, result = DeterministicRiskVetoAgent(risk_mgr).evaluate(
            capital=100000.0, current_exposure=0.0, open_positions=0,
            daily_loss_pct=2.5, consecutive_losses=0, entry_price=100.0, stop_price=95.0,
        )
        self.assertEqual(assessment.decision, "VETO")
        self.assertFalse(result.approved)

    def test_digital_twin_flash_crash_stress_test(self):
        stressed = MarketDigitalTwin().run_stress_test(self.candles, scenario="FLASH_CRASH")
        self.assertEqual(len(stressed), len(self.candles) + 1)
        self.assertLess(stressed[-1]["close"], self.candles[-1]["close"] * 0.99)

    def test_meta_agent_orchestration_cycle(self):
        result = self.coordinator.process_cycle(
            candles=self.candles, capital=100000.0, current_exposure=0.0,
            open_positions=0, daily_loss_pct=0.0, consecutive_losses=0, stop_price=120.0,
        )
        self.assertIn(result["action"], ("BUY", "HOLD", "VETO"))

    def test_analyst_accepts_ordered_aware_candles_and_stress_replay(self):
        start = datetime(2026, 11, 2, 3, 45, tzinfo=timezone.utc)
        candles = [
            row | {"timestamp": (start + timedelta(minutes=i)).isoformat()}
            for i, row in enumerate(self.candles)
        ]
        self.assertEqual(self.coordinator.analyst.analyze(candles).decision, "BUY")
        stressed = self.coordinator.digital_twin.run_stress_test(candles)
        self.assertEqual(datetime.fromisoformat(stressed[-1]["timestamp"]),
                         start + timedelta(minutes=len(candles)))
        self.assertNotEqual(self.coordinator.analyst.analyze(stressed).evidence, "Invalid candle evidence.")

    def test_invalid_chronology_holds_before_risk_evaluation(self):
        bad_stamps = ("1", "2026-11-02T10:00:00+05:30", None)
        for stamp in bad_stamps:
            with self.subTest(stamp=stamp):
                broken = [dict(row) for row in self.candles]
                broken[-1]["timestamp"] = stamp
                result = self.coordinator.process_cycle(
                    candles=broken, capital=100000.0, current_exposure=0.0, open_positions=0,
                    daily_loss_pct=0.0, consecutive_losses=0, stop_price=120.0,
                )
                self.assertEqual(result["action"], "HOLD")
                self.assertEqual(result["analyst_assessment"].confidence, 0.0)
                self.assertNotIn("risk_result", result)


if __name__ == "__main__":
    unittest.main()


def test_choppy_series_abstains_and_bull_path_obeys_drawdown():
    coordinator = MetaAgentCoordinator()
    def rows(prices):
        return [{"open": p, "high": p + 1, "low": p - 1, "close": p, "volume": 1000}
                for p in prices]
    choppy = coordinator.analyst.analyze(rows([100, 101] * 10))
    assert choppy.decision == "HOLD" and choppy.directional_efficiency < 0.25
    rising = rows(range(100, 125))
    result = coordinator.process_cycle(rising, 50000, 0, 0, 0, 0, 120, current_drawdown_pct=11)
    assert result["action"] == "VETO" and "drawdown" in result["reason"].lower()
    assert result["analyst_assessment"].directional_efficiency == 1.0
