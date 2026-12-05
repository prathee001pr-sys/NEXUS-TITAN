"""Real local specialist invocations, no credentials, approvals or source deployment."""
import pytest

from scripts.run_evolve_specialist_acceptance import run_acceptance,EXPECTED
from nexus_titan.self_improvement import (
    EvolutionAgentCoordinator, LearningStore, StrategyEvidenceRegistry, TitanEvolveEngine,
)
from nexus_titan.self_improvement.agents import (
    OpenAICompatibleProvider,QualityAssuranceAgent,EvolutionAgentContext,
)


def test_fixed_twelve_specialist_cycle(monkeypatch):
    def forbidden(*args,**kwargs):
        pytest.fail("Offline cycle must not inspect LLM environment")
    monkeypatch.setattr(OpenAICompatibleProvider,"from_environment",forbidden)
    result=run_acceptance()
    assert result["status"]=="FIXED_SYNTHETIC_CYCLE_PASSED",result
    assert result["expected_specialists"]==result["observed_specialists"]==result["audit_rows"]==12
    assert {r["agent_id"] for r in result["specialists"]}==set(EXPECTED)
    assert result["all_deployed_agents_verified"] is result["live_trading_authorized"] is False


@pytest.mark.parametrize("passed",[1,"false","true",None,False],ids=("integer","false-string","true-string","none","false-bool"))
def test_qa_does_not_accept_truthy_test_claim(tmp_path,passed):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"test.sqlite"))
    src=tmp_path/"src"
    src.mkdir()
    (src/"x.py").write_text("x=1\n")
    result=QualityAssuranceAgent().run(EvolutionAgentContext(engine,{"test_summary":{"passed":passed}},tmp_path))
    assert result.status=="INCOMPLETE_OR_FAILED"


def test_qa_missing_source_cannot_pass(tmp_path):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"test.sqlite"))
    result=QualityAssuranceAgent().run(EvolutionAgentContext(engine,{"test_summary":{"passed":True}},tmp_path))
    assert result.status=="INCOMPLETE_OR_FAILED"
    assert result.artifacts["source_files_checked"]==0


def test_offline_mode_rejects_supplied_provider(tmp_path):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"test.sqlite"))
    with pytest.raises(ValueError):
        EvolutionAgentCoordinator(engine,llm_provider=object(),llm_enabled=False)


def test_self_analysis_restart_replay_does_not_inflate_regime_evidence(tmp_path):
    database = tmp_path / "memory.sqlite"
    candles = [{"close": 100 + i} for i in range(21)]
    payload = {
        "candles": candles,
        "performance_metrics": {"total_trades": 12},
        "strategy_leaderboard": [{"strategy": "ema", "total_trades": 12, "return_pct": 2}],
    }

    def analyze():
        engine = TitanEvolveEngine(LearningStore(database))
        results = EvolutionAgentCoordinator(engine, llm_enabled=False).run_cycle(payload)
        return next(item for item in results if item.agent_id == "SELF_ANALYSIS")

    first, replay, second_replay = analyze(), analyze(), analyze()
    assert first.artifacts["regime_observations_recorded"] == 12
    assert replay.artifacts["regime_observations_recorded"] == 0
    assert second_replay.artifacts["regime_recommendation"]["status"] == "NO_RECOMMENDATION"
    with LearningStore(database)._connect() as db:
        assert db.execute("SELECT SUM(observations) FROM strategy_regime_evidence").fetchone()[0] == 12

    payload["strategy_leaderboard"][0]["total_trades"] = 40
    payload["strategy_leaderboard"].insert(0, {"strategy": "sma", "total_trades": 32})
    assert analyze().status == "ERROR"
    with LearningStore(database)._connect() as db:
        assert db.execute("SELECT SUM(observations) FROM strategy_regime_evidence").fetchone()[0] == 12

    registry = StrategyEvidenceRegistry(database)
    registry.record("ema", "TRENDING_UP", 40, 2, 0, None, "evolve-cycle:ema")
    assert registry.recommend("TRENDING_UP").status == "NO_RECOMMENDATION"
    with LearningStore(database)._connect() as db:
        assert db.execute("SELECT SUM(observations) FROM strategy_regime_evidence").fetchone()[0] == 52
