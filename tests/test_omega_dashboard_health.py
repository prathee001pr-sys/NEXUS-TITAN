"""Dashboard integration for local EVOLVE health; no model or order calls."""
from nexus_titan.dashboard.api_service import DashboardBackendService
from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine


def test_dashboard_exposes_local_evolve_health_without_agent_execution(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    engine = TitanEvolveEngine(store)
    service = DashboardBackendService(starting_capital=50000, evolve_engine=engine)
    for _ in range(3):
        store.audit("EVOLVE_AGENT_RUN", "agent", "DEEP_RESEARCH",
                    {"status": "ERROR", "duration_ms": 20, "summary": "private error"})
    before = service.get_evolve_health()
    assert before["agents"]["DEEP_RESEARCH"]["health"] == "REPEATED_FAILURE_REVIEW"
    telemetry = service.get_system_telemetry()
    assert telemetry["self_improvement_health"] == before
    assert telemetry["safety"]["live_trading_enabled"] is False
    assert "private error" not in str(telemetry["self_improvement_health"])
    assert service.get_evolve_health() == before
    assert not store.list_learnings()
