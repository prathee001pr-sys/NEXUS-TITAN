"""Offline tests for explicit OMEGA multi-model research review."""
import pytest

from nexus_titan.self_improvement.agents import EvolutionAgentCoordinator
from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.llm_research import LLMResearchService
from nexus_titan.self_improvement.research_sources import ResearchDocument


class FakeProvider:
    def __init__(self, findings, fail=False):
        self.findings = findings
        self.fail = fail
        self.calls = []

    def complete_json(self, system, user, max_tokens):
        self.calls.append((system, user, max_tokens))
        if self.fail:
            raise RuntimeError("private provider error")
        return {"summary": "Research summary", "findings": self.findings,
                "uncertainties": ["Sample too small"], "suggested_experiments": [],
                "skill_draft": {"name": "candidate", "description": "research",
                                "instructions": "review only"},
                "live_trading_authorized": True, "unexpected": "untrusted"}


def docs():
    return [ResearchDocument(title="Synthetic study", text="Synthetic evidence",
                             source="fixture")]


def engine(tmp_path):
    return TitanEvolveEngine(LearningStore(tmp_path / "memory.sqlite"))


def test_multi_model_same_inputs_and_unverified_differences(tmp_path):
    e = engine(tmp_path)
    primary = FakeProvider(["Common finding", "Primary only"])
    reviewer = FakeProvider([" common  finding ", "Reviewer only"])
    result = LLMResearchService(e, primary).cross_review(docs(), reviewer)
    assert primary.calls == reviewer.calls and len(primary.calls) == 1
    assert result["comparisons"]["findings"] == {
        "exact_matches": ["common finding"], "primary_only": ["primary only"],
        "reviewer_only": ["reviewer only"]}
    assert "skill_draft" not in result and "unexpected" not in result
    assert result["live_trading_authorized"] is False
    assert result["independent_test_verified"] is False
    assert e.store.get_learning(result["learning_id"]).confidence == 0.0


def test_failed_second_model_does_not_persist_partial_review(tmp_path):
    e = engine(tmp_path)
    primary, reviewer = FakeProvider(["finding"]), FakeProvider([], fail=True)
    with pytest.raises(RuntimeError):
        LLMResearchService(e, primary).cross_review(docs(), reviewer)
    assert not e.store.list_learnings(topic="llm-multi-model-research-review")


def test_duplicate_provider_rejected_before_request(tmp_path):
    primary = FakeProvider(["finding"])
    with pytest.raises(ValueError, match="distinct"):
        LLMResearchService(engine(tmp_path), primary).cross_review(docs(), primary)
    assert not primary.calls


def test_coordinator_review_is_opt_in_and_does_not_generate_skill(tmp_path):
    e = engine(tmp_path)
    primary, reviewer = FakeProvider(["finding"]), FakeProvider(["other"])
    coordinator = EvolutionAgentCoordinator(e, primary, llm_reviewer=reviewer)
    outcomes = coordinator.run_cycle({"research_documents": docs(), "multi_model_review": True})
    by_id = {outcome.agent_id: outcome for outcome in outcomes}
    assert by_id["DEEP_RESEARCH"].status == "LLM_SYNTHESIS_UNVERIFIED"
    assert by_id["SKILL_DEVELOPMENT"].status == "IDLE"
    assert by_id["VALIDATION_PROMOTION"].status == "BLOCKED"
    assert len(primary.calls) == len(reviewer.calls) == 1
    coordinator.run_cycle({"research_documents": docs()})
    assert len(primary.calls) == 2 and len(reviewer.calls) == 1


def test_missing_reviewer_never_silently_falls_back(tmp_path):
    primary = FakeProvider(["finding"])
    coordinator = EvolutionAgentCoordinator(engine(tmp_path), primary)
    outcomes = coordinator.run_cycle({"research_documents": docs(), "multi_model_review": True})
    assert next(o for o in outcomes if o.agent_id == "DEEP_RESEARCH").status == "PROVIDER_ERROR"
    assert not primary.calls


def test_single_model_output_drops_unexpected_authority_fields(tmp_path):
    result = LLMResearchService(engine(tmp_path), FakeProvider(["finding"])).synthesize(docs())
    assert "live_trading_authorized" not in result and "unexpected" not in result
    assert result["verification_status"] == "UNVERIFIED_REQUIRES_HUMAN_REVIEW"


def test_model_review_replay_is_content_addressed_and_provenance_bound(tmp_path):
    from types import SimpleNamespace
    e = engine(tmp_path)
    primary = FakeProvider(["finding"])
    reviewer = FakeProvider(["different"])
    primary.config = SimpleNamespace(base_url="https://example.test/v1", model="first", api_key="not-for-storage")
    reviewer.config = SimpleNamespace(base_url="https://example.test/v1", model="second", api_key="not-for-storage")
    service = LLMResearchService(e, primary)
    first = service.cross_review(docs(), reviewer)
    assert first["added"] and first["primary_provider"]["model"] == "first"
    assert first["reviewer_provider"]["model"] == "second"
    record = e.store.get_learning(first["learning_id"])
    assert "not-for-storage" not in record.content
    assert "example.test" not in record.content
    replay = LLMResearchService(TitanEvolveEngine(LearningStore(e.store.db_path)), primary).cross_review(docs(), reviewer)
    assert replay == {**first, "added": False}
    reviewer.findings = ["new result"]
    later = service.cross_review(docs(), reviewer)
    assert later["added"] and later["learning_id"] != first["learning_id"]
    assert len(e.store.list_learnings(topic="llm-multi-model-research-review")) == 2


def test_same_canonical_model_endpoint_is_rejected(tmp_path):
    from types import SimpleNamespace
    primary, reviewer = FakeProvider(["first"]), FakeProvider(["second"])
    primary.config = SimpleNamespace(base_url="https://example.test/v1/", model="same")
    reviewer.config = SimpleNamespace(base_url="https://example.test/v1/chat/completions", model="same")
    with pytest.raises(ValueError, match="must differ"):
        LLMResearchService(engine(tmp_path), primary).cross_review(docs(), reviewer)
    assert not primary.calls and not reviewer.calls
