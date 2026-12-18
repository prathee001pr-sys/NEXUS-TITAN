"""Skill content binding, provenance and replay protection; offline only."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.agents import (
    EvolutionAgentContext, LearningMemoryAgent, SkillDevelopmentAgent,
)


def draft(engine, ids=()):
    return engine.propose_skill_draft("Review", "Research review", "Inspect evidence.", "Observed gap", ids)


def test_draft_replay_concurrent_and_restart(tmp_path):
    path = tmp_path / "memory.db"
    engine = TitanEvolveEngine(LearningStore(path))
    lesson = engine.learn("review", "Check missing bars", "synthetic", "fixture", 0.5)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: draft(engine, [lesson.learning_id]), range(2)))
    assert sorted(created for _, created in results) == [False, True]
    prop = results[0][0]
    restarted = TitanEvolveEngine(LearningStore(path))
    replay, created = draft(restarted, [lesson.learning_id, lesson.learning_id])
    assert replay == prop and not created
    assert restarted.get_status()["proposals"] == 1
    assert restarted.get_status()["active_skills"] == 0


def test_draft_promotion_rejects_substituted_instructions(tmp_path):
    engine = TitanEvolveEngine(LearningStore(tmp_path / "memory.db"))
    prop, _ = draft(engine)
    engine.record_experiment(prop.proposal_id, 1, 2, "score", 40, True, True)
    with pytest.raises(PermissionError, match="original"):
        engine.approve_and_promote_skill(prop.proposal_id, "Review", "Research review", "Different.", "owner")
    assert engine.list_active_skills() == []
    result = engine.approve_and_promote_skill(prop.proposal_id, "Review", "Research review", "Inspect evidence.", "owner")
    assert result.instructions == "Inspect evidence."
    replay, created = draft(engine)
    assert replay.status == "PROMOTED" and not created


def test_draft_rechecks_learning_snapshot(tmp_path):
    engine = TitanEvolveEngine(LearningStore(tmp_path / "memory.db"))
    lesson = engine.learn("review", "Original", "synthetic", "fixture", 0.5)
    prop, _ = draft(engine, [lesson.learning_id])
    engine.record_experiment(prop.proposal_id, 1, 2, "score", 40, True, True)
    with engine.store._connect() as db:
        db.execute("UPDATE learnings SET content='Changed' WHERE learning_id=?", (lesson.learning_id,))
    with pytest.raises(PermissionError, match="changed"):
        engine.approve_and_promote_skill(prop.proposal_id, "Review", "Research review", "Inspect evidence.", "owner")
    assert not engine.list_active_skills()


def test_unknown_learning_cannot_create_draft(tmp_path):
    engine = TitanEvolveEngine(LearningStore(tmp_path / "memory.db"))
    with pytest.raises(ValueError, match="missing"):
        draft(engine, ["missing"])
    assert engine.get_status()["proposals"] == 0


def test_specialists_share_memory_references_only_on_opt_in(tmp_path):
    engine = TitanEvolveEngine(LearningStore(tmp_path / "memory.db"))
    lesson = engine.learn("review", "Review gaps", "synthetic", "fixture", 0.5)
    idea = {"name": "Review", "instructions": "Inspect evidence."}
    context = EvolutionAgentContext(engine, {"memory_query": "review", "skill_idea": idea})
    assert LearningMemoryAgent().run(context).artifacts["retrieved_ids"] == [lesson.learning_id]
    first = SkillDevelopmentAgent().run(context)
    assert first.artifacts["evidence_count"] == 0
    idea["reuse_memory"] = True
    second = SkillDevelopmentAgent().run(context)
    assert second.artifacts["evidence_count"] == 1
    assert first.artifacts["proposal_id"] != second.artifacts["proposal_id"]
    third = SkillDevelopmentAgent().run(context)
    assert third.artifacts["proposal_id"] == second.artifacts["proposal_id"]
    assert third.artifacts["created"] is False
    assert not engine.list_active_skills()


def test_skill_draft_receipt_tamper_fails_closed(tmp_path):
    engine = TitanEvolveEngine(LearningStore(tmp_path / "memory.db"))
    prop, _ = draft(engine)
    engine.record_experiment(prop.proposal_id, 1, 2, "score", 40, True, True)
    with engine.store._connect() as db:
        db.execute("DELETE FROM skill_drafts WHERE proposal_id=?", (prop.proposal_id,))
    with pytest.raises(PermissionError, match="missing"):
        engine.approve_and_promote_skill(prop.proposal_id, "Review", "Research review", "Inspect evidence.", "owner")
    assert not engine.list_active_skills()
