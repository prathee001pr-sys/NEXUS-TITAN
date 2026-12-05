"""Offline research-only candidate lineage and declared benchmark receipt tests."""
import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest

from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.agents import EvolutionAgentContext, SelfCodingAgent
from nexus_titan.self_improvement.code_proposals import CodeChangeProposalManager


REL = "src/nexus_titan/research/probe.py"
BASE = "def signal(x):\n    return x\n"


@pytest.fixture
def env(tmp_path):
    target = tmp_path / REL
    target.parent.mkdir(parents=True)
    target.write_text(BASE)
    manager = CodeChangeProposalManager(tmp_path/"evolve.sqlite")
    return tmp_path, target, manager


def propose(env, offset=1, parent=None):
    root, _, manager = env
    return manager.propose_evolution(root, REL, f"def signal(x):\n    return x + {offset}\n",
                                     "synthetic revision", parent_id=parent)


def pins(item):
    return dict(suite_sha256="1"*64, base_sha256=item.base_sha256,
                candidate_sha256=item.candidate_sha256, baseline_artifact_sha256="2"*64,
                candidate_artifact_sha256="3"*64,
                baseline_cases={"a": True, "b": False, "c": True},
                candidate_cases={"a": True, "b": True, "c": True})


def test_atomic_concurrent_dedup_restart(env):
    root, target, manager = env
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: propose(env), range(2)))
    assert sorted(x[2] for x in results) == [False, True]
    assert results[0][0].change_id == results[1][0].change_id
    restarted = CodeChangeProposalManager(manager.db_path)
    item, manifest, created = propose((root, target, restarted))
    assert not created and manifest["depth"] == 1
    assert target.read_text() == BASE


def test_benchmark_receipt_and_manual_merge_block(env):
    root, target, manager = env
    item, _, _ = propose(env)
    report = manager.record_evolution_benchmark(root, item.change_id, **pins(item))
    assert report["disposition"] == "FURTHER_REVIEW_ONLY" and report["fixed_cases"] == ["b"]
    assert not report["independent_runner_verified"] and not report["source_executed"]
    assert not manager.record_evolution_benchmark(root, item.change_id, **pins(item))["added"]
    with pytest.raises(PermissionError, match="research-only"):
        manager.mark_reviewed(item.change_id, "owner", True)
    with pytest.raises(ValueError, match="rewritten"):
        manager.record_evolution_benchmark(root, item.change_id, **(pins(item) | {"suite_sha256": "4"*64}))
    assert target.read_text() == BASE


def test_failure_feedback_and_rejected_parent_lineage(env):
    root, target, manager = env
    item, _, _ = propose(env)
    report = manager.record_evolution_benchmark(root, item.change_id,
        **(pins(item) | {"candidate_cases": {"a": False, "b": True, "c": True}}))
    assert report["regressed_cases"] == ["a"] and report["disposition"] == "REVISE_OR_REJECT"
    with pytest.raises(PermissionError, match="rejected parent"):
        propose(env, 2, item.change_id)
    manager.mark_reviewed(item.change_id, "owner", False)
    child, lineage, _ = propose(env, 2, item.change_id)
    assert lineage["depth"] == 2 and lineage["parent_id"] == item.change_id
    assert manager.evolution_feedback(item.change_id)["benchmark"]["regressed_cases"] == ["a"]
    with pytest.raises(ValueError, match="different lineage"):
        propose(env, 1, child.change_id)
    assert target.read_text() == BASE


def test_depth_budget(env):
    _, _, manager = env
    parent = None
    for i in range(1, 5):
        item, manifest, _ = propose(env, i, parent)
        assert manifest["depth"] == i
        manager.mark_reviewed(item.change_id, "owner", False)
        parent = item.change_id
    with pytest.raises(ValueError, match="depth"):
        propose(env, 5, parent)


@pytest.mark.parametrize("mutation", [{"candidate_sha256": "0"*64},
    {"candidate_cases": {"a": True, "b": True, "c": 1}},
    {"candidate_cases": {"a": True, "b": True, "d": True}}])
def test_benchmark_bad_inputs(env, mutation):
    root, _, manager = env
    item, _, _ = propose(env)
    with pytest.raises(ValueError):
        manager.record_evolution_benchmark(root, item.change_id, **(pins(item) | mutation))
    assert manager.evolution_feedback(item.change_id)["benchmark"] is None


def test_stale_base_and_feedback_tamper(env):
    root, target, manager = env
    item, _, _ = propose(env)
    manager.record_evolution_benchmark(root, item.change_id, **pins(item))
    target.write_text("def signal(x):\n    return 0\n")
    with pytest.raises(ValueError, match="digest"):
        manager.record_evolution_benchmark(root, item.change_id, **pins(item))
    with manager._connect() as db:
        db.execute("UPDATE code_evolution_benchmarks SET report_sha256='wrong'")
    with pytest.raises(ValueError, match="integrity"):
        manager.evolution_feedback(item.change_id)


def test_static_api_regression_is_reported(env):
    root, target, manager = env
    item, manifest, _ = manager.propose_evolution(root, REL, "def signal(x, y):\n    return x+y\n", "fixture")
    assert manifest["top_level_api_regressions"] == ["signal"]
    report = manager.record_evolution_benchmark(root, item.change_id, **pins(item))
    assert "STATIC_API_REGRESSION" in report["blockers"]
    assert target.read_text() == BASE


def test_existing_self_coding_agent_uses_archive(env):
    root, target, manager = env
    engine = TitanEvolveEngine(LearningStore(manager.db_path))
    context = EvolutionAgentContext(engine, {"candidate_path": REL,
        "candidate_code": "def signal(x):\n    return x+1\n", "code_evolution": True}, root)
    first = SelfCodingAgent().run(context)
    assert first.status == "PROPOSED_FOR_REVIEW" and first.artifacts["created"]
    assert not SelfCodingAgent().run(context).artifacts["created"]
    manager.mark_reviewed(first.artifacts["change_id"], "owner", False)
    context.payload.update(code_parent_id=first.artifacts["change_id"],
                           candidate_code="def signal(x):\n    return x+2\n")
    child = SelfCodingAgent().run(context)
    assert child.artifacts["lineage"]["depth"] == 2
    assert child.artifacts["parent_feedback"]["status"] == "REJECTED"
    assert target.read_text() == BASE
