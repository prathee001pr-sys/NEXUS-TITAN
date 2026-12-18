"""Offline operational health checks; not trading performance measurements."""
import pytest

from nexus_titan.self_improvement.agents import EvolutionAgentCoordinator, SpecialistAgent
from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine


def event(store, agent, status, duration=1):
    store.audit("EVOLVE_AGENT_RUN", "agent", agent,
                {"status": status, "duration_ms": duration, "summary": "fixture"})


def test_no_history_and_idle_are_not_performance_evidence(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    event(store, "A", "IDLE")
    report = store.specialist_health(("A", "B"))
    assert report["agents"]["A"]["idle_events"] == 1
    for row in report["agents"].values():
        assert row["health"] == "NO_ACTIVE_HISTORY"
        assert row["active_duration_p95_ms"] is None
    assert not report["automatic_agent_mutation_authorized"]
    assert not report["live_trading_authorized"]


def test_recent_active_failure_streak_survives_restart(tmp_path):
    path = tmp_path / "memory.sqlite"
    store = LearningStore(path)
    for status, duration in (("COMPLETED", 10), ("ERROR", 20), ("IDLE", 1000),
                             ("PROVIDER_ERROR", 30), ("ERROR", 40)):
        event(store, "A", status, duration)
    event(store, "B", "COMPLETED", 500)
    store.audit("OTHER_EVENT", "agent", "A", {"status": "ERROR", "duration_ms": 999})
    report = LearningStore(path).specialist_health(("A",), window=4)["agents"]["A"]
    assert report["events"] == 4 and report["active_events"] == 3
    assert report["error_events"] == report["consecutive_active_errors"] == 3
    assert report["active_duration_p95_ms"] == 40
    assert report["health"] == "REPEATED_FAILURE_REVIEW"
    event(store, "A", "COMPLETED", 5)
    updated = store.specialist_health(("A",), window=5)["agents"]["A"]
    assert updated["consecutive_active_errors"] == 0
    assert updated["health"] == "ERROR_REVIEW"


def test_blocked_status_is_not_an_execution_failure(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    event(store, "A", "BLOCKED", 2)
    event(store, "A", "PROMOTION_BLOCKED", 3)
    row = store.specialist_health(("A",))["agents"]["A"]
    assert row["error_events"] == 0
    assert row["status_counts"] == {"PROMOTION_BLOCKED": 1, "BLOCKED": 1}
    assert row["health"] == "NO_RECORDED_ERROR_IN_WINDOW"


def test_malformed_history_fails_diagnostic_closed(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    event(store, "A", "COMPLETED", True)
    event(store, "A", "UNKNOWN_STATUS")
    event(store, "A", "COMPLETED", 5)
    with store._connect() as db:
        db.execute("UPDATE audit_log SET details_json='{' WHERE audit_id=1")
    row = store.specialist_health(("A",))["agents"]["A"]
    assert row["invalid_events"] == 2
    assert row["health"] == "EVIDENCE_INVALID"


@pytest.mark.parametrize("ids,window", [((), 30), (("A", "A"), 30), (("A",), True),
                                         (("A",), 101), (("A",), 0), (("",), 30)])
def test_health_scope_bounds(tmp_path, ids, window):
    with pytest.raises(ValueError, match="scope"):
        LearningStore(tmp_path / "memory.sqlite").specialist_health(ids, window=window)


def test_coordinator_health_is_read_only(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    coordinator = EvolutionAgentCoordinator(TitanEvolveEngine(store), llm_enabled=False)
    roster = coordinator.agent_ids
    before = coordinator.health_report()
    assert set(before["agents"]) == set(roster)
    outcomes = coordinator.run_cycle({"specialist_health_window": 5})
    manager = next(row for row in outcomes if row.agent_id == "EVOLUTION_MANAGER")
    assert manager.artifacts["specialist_health"]["window_per_agent"] == 5
    after = coordinator.health_report()
    assert all(row["events"] == 1 for row in after["agents"].values())
    assert coordinator.health_report() == after
    assert coordinator.agent_ids == roster
    assert not store.list_learnings()


def test_recorded_agent_failure_excludes_private_payload(tmp_path):
    class Broken(SpecialistAgent):
        agent_id = "BROKEN_FIXTURE"
        def run(self, context):
            raise RuntimeError("private fixture content")
    store = LearningStore(tmp_path / "memory.sqlite")
    coordinator = EvolutionAgentCoordinator(TitanEvolveEngine(store), llm_enabled=False)
    coordinator.agents = (Broken(),)
    for _ in range(3):
        coordinator.run_cycle()
    report = coordinator.health_report()
    assert report["agents"]["BROKEN_FIXTURE"]["health"] == "REPEATED_FAILURE_REVIEW"
    assert "private fixture content" not in str(report)


def test_health_backlog_prioritizes_integrity_and_failures(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    event(store, "A", "COMPLETED", True)
    for _ in range(3):
        event(store, "B", "ERROR")
    event(store, "C", "PROVIDER_ERROR")
    for duration in [10] * 5 + [210] * 5:
        event(store, "D", "COMPLETED", duration)
    event(store, "E", "IDLE")
    report = store.specialist_health(("E", "D", "C", "B", "A"))
    assert [row["agent_id"] for row in report["research_review_backlog"]] == ["A", "B", "C", "D", "E"]
    assert report["agents"]["D"]["completed_latency_comparison"] == {
        "recent_median_ms": 210, "previous_median_ms": 10,
        "sample_per_group": 5, "review_required": True}
    assert not report["automatic_agent_mutation_authorized"]
    assert not store.list_learnings()


def test_latency_review_excludes_idle_and_errors_and_requires_two_groups(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    for _ in range(5):
        event(store, "A", "COMPLETED", 10)
        event(store, "A", "IDLE", 5000)
        event(store, "A", "ERROR", 1000)
    for _ in range(4):
        event(store, "A", "COMPLETED", 220)
    thin = store.specialist_health(("A",))["agents"]["A"]["completed_latency_comparison"]
    assert thin["recent_median_ms"] is None
    event(store, "A", "COMPLETED", 220)
    report = store.specialist_health(("A",))["agents"]["A"]["completed_latency_comparison"]
    assert report["review_required"] and report["previous_median_ms"] == 10
    assert report["recent_median_ms"] == 220


def test_latency_review_does_not_use_malformed_evidence(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    for duration in [10] * 5 + [210] * 5:
        event(store, "A", "COMPLETED", duration)
    event(store, "A", "COMPLETED", True)
    report = store.specialist_health(("A",))
    assert report["agents"]["A"]["completed_latency_comparison"]["recent_median_ms"] is None
    assert [row["action"] for row in report["research_review_backlog"]] == ["RECONCILE_AUDIT_HISTORY"]


def test_review_checkpoint_is_idempotent_across_restart(tmp_path):
    import json
    path = tmp_path / "memory.sqlite"
    store = LearningStore(path)
    for _ in range(3):
        event(store, "A", "ERROR")
    first = store.checkpoint_specialist_review(("A",))
    assert first["new_records"] == 1 and first["reused_records"] == 0
    assert first["tasks"][0]["action"] == "REPRODUCE_REPEATED_FAILURE"
    identity = first["tasks"][0]["learning_id"]
    record = store.get_learning(identity)
    body = json.loads(record.content)
    assert body["status"] == "UNTESTED_RESEARCH_REVIEW"
    assert body["observation"]["consecutive_active_errors"] == 3
    assert len(body["observation"]["audit_window_sha256"]) == 64
    assert record.confidence == 0.0
    assert body["independent_test_verified"] is False
    assert body["paper_order_authorized"] is False
    reopened = LearningStore(path)
    repeated = reopened.checkpoint_specialist_review(("A",))
    assert repeated["tasks"] == first["tasks"]
    assert repeated["new_records"] == 0 and repeated["reused_records"] == 1
    assert reopened.get_learning(identity) == record


def test_new_audit_event_creates_new_review_without_rewriting_old(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    for _ in range(3):
        event(store, "A", "ERROR")
    first = store.checkpoint_specialist_review(("A",), window=3)
    old = store.get_learning(first["tasks"][0]["learning_id"])
    event(store, "A", "ERROR")
    later = store.checkpoint_specialist_review(("A",), window=3)
    assert later["new_records"] == 1
    assert later["tasks"][0]["learning_id"] != old.learning_id
    assert store.get_learning(old.learning_id) == old
    assert len(store.list_learnings(topic="evolve-specialist-review-task")) == 2


def test_checkpoint_uses_pinned_audit_content_not_private_summary(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    store.audit("EVOLVE_AGENT_RUN", "agent", "A",
                {"status": "ERROR", "duration_ms": 1, "summary": "private payload"})
    first = store.checkpoint_specialist_review(("A",))
    row = store.get_learning(first["tasks"][0]["learning_id"])
    assert "private payload" not in row.content
    with store._connect() as db:
        db.execute("UPDATE audit_log SET details_json=? WHERE audit_id=1",
                   ('{"status":"ERROR","duration_ms":1,"summary":"changed"}',))
    second = store.checkpoint_specialist_review(("A",))
    assert second["new_records"] == 1
    assert second["tasks"][0]["learning_id"] != row.learning_id


def test_coordinator_checkpoint_does_not_run_or_modify_specialists(tmp_path):
    class MustNotRun(SpecialistAgent):
        agent_id = "FIXTURE"
        def run(self, context):
            raise AssertionError("must not run")
    store = LearningStore(tmp_path / "memory.sqlite")
    engine = TitanEvolveEngine(store)
    coordinator = EvolutionAgentCoordinator(engine, llm_enabled=False)
    coordinator.agents = (MustNotRun(),)
    before = coordinator.health_report()
    review = coordinator.checkpoint_improvement_review()
    assert review["tasks"][0]["action"] == "COLLECT_SUPERVISED_OPERATIONAL_EVIDENCE"
    assert coordinator.health_report() == before
    assert coordinator.agent_ids == ("FIXTURE",)
    assert not engine.list_active_skills()
    assert review["automatic_agent_mutation_authorized"] is False
    with store._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_healthy_history_has_no_review_tasks(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    event(store, "A", "COMPLETED", 10)
    result = store.checkpoint_specialist_review(("A",))
    assert result["tasks"] == [] and result["new_records"] == 0
    assert not store.list_learnings()


def test_fixed_error_review_waits_then_records_and_never_reselects(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    for status in ("ERROR", "COMPLETED", "ERROR", "COMPLETED", "ERROR"):
        event(store, "A", status)
    task = store.checkpoint_specialist_review(("A",), window=5)["tasks"][0]["learning_id"]
    for _ in range(4):
        event(store, "A", "COMPLETED")
    waiting = store.evaluate_specialist_error_review(task)
    assert waiting["disposition"] == "AWAITING_FIXED_WINDOW"
    assert waiting["record_id"] is None
    event(store, "A", "ERROR")
    result = store.evaluate_specialist_error_review(task)
    assert result["disposition"] == "LOWER_OBSERVED_ERROR_RATE"
    assert result["baseline"]["error_events"] == 3
    assert result["later"]["error_events"] == 1
    assert result["added"] and not result["independent_test_verified"]
    assert not result["strategy_promotion_authorized"]
    for _ in range(5):
        event(store, "A", "ERROR")
    replay = LearningStore(store.db_path).evaluate_specialist_error_review(task)
    assert replay == {**result, "added": False}


def test_error_review_refuses_changed_baseline(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    for _ in range(5):
        event(store, "A", "ERROR")
    task = store.checkpoint_specialist_review(("A",), window=5)["tasks"][0]["learning_id"]
    with store._connect() as db:
        db.execute("UPDATE audit_log SET details_json=? WHERE audit_id=1",
                   ('{"status":"COMPLETED","duration_ms":1}',))
    with pytest.raises(ValueError, match="Pinned specialist audit window"):
        store.evaluate_specialist_error_review(task)
    assert not store.list_learnings(topic="evolve-specialist-error-review")


@pytest.mark.parametrize("later_status,expected", [
    ("ERROR", "HIGHER_OBSERVED_ERROR_RATE"),
    ("IDLE", "INSUFFICIENT_ACTIVE_EVIDENCE"),
])
def test_error_review_preserves_negative_and_thin_results(tmp_path, later_status, expected):
    store = LearningStore(tmp_path / "memory.sqlite")
    for status in ("ERROR", "COMPLETED", "COMPLETED", "COMPLETED", "COMPLETED"):
        event(store, "A", status)
    task = store.checkpoint_specialist_review(("A",), window=5)["tasks"][0]["learning_id"]
    for _ in range(5):
        event(store, "A", later_status)
    result = store.evaluate_specialist_error_review(task)
    assert result["disposition"] == expected and result["added"]
    assert not result["automatic_agent_mutation_authorized"]


def test_completed_error_review_cannot_return_to_waiting_after_history_deletion(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    for _ in range(5):
        event(store, "A", "ERROR")
    task = store.checkpoint_specialist_review(("A",), window=5)["tasks"][0]["learning_id"]
    for _ in range(5):
        event(store, "A", "COMPLETED")
    completed = store.evaluate_specialist_error_review(task)
    with store._connect() as db:
        db.execute("DELETE FROM audit_log WHERE audit_id=?",
                   (completed["later"]["newest_audit_id"],))
    with pytest.raises(ValueError, match="window is incomplete"):
        store.evaluate_specialist_error_review(task)


def test_isolated_review_workflow_connects_health_checkpoint_and_evaluation(tmp_path):
    class NeverCall:
        def complete_json(self, *args, **kwargs):
            raise AssertionError("provider must not be called")
    store = LearningStore(tmp_path / "memory.sqlite")
    coordinator = EvolutionAgentCoordinator(TitanEvolveEngine(store), NeverCall())
    for _ in range(5):
        event(store, "DEEP_RESEARCH", "ERROR")
    health = coordinator.run_improvement_review({"operation": "health", "window": 5})
    assert health["result"]["agents"]["DEEP_RESEARCH"]["error_events"] == 5
    assert not health["agent_cycle_executed"] and health["provider_requests"] == 0
    checkpoint = coordinator.run_improvement_review({"operation": "checkpoint", "window": 5})
    task = next(row for row in checkpoint["result"]["tasks"] if row["agent_id"] == "DEEP_RESEARCH")
    for _ in range(5):
        event(store, "DEEP_RESEARCH", "COMPLETED")
    result = coordinator.run_improvement_review({"operation": "evaluate", "learning_id": task["learning_id"]})
    assert result["result"]["disposition"] == "LOWER_OBSERVED_ERROR_RATE"
    assert not result["strategy_promotion_authorized"] and not result["live_trading_authorized"]
    assert coordinator.health_report(window=5)["agents"]["DEEP_RESEARCH"]["events"] == 5


@pytest.mark.parametrize("review_request", [
    {"operation": "checkpoint", "promote_skill": True},
    {"operation": "evaluate", "learning_id": "bad", "window": 5},
    {"operation": "run_agent"}, {"operation": "health", "window": True},
    {"operation": "health", "agents": ["A"]},
])
def test_isolated_review_rejects_mixed_or_invalid_requests(tmp_path, review_request):
    store = LearningStore(tmp_path / "memory.sqlite")
    coordinator = EvolutionAgentCoordinator(TitanEvolveEngine(store), llm_enabled=False)
    with pytest.raises(ValueError):
        coordinator.run_improvement_review(review_request)
    assert not store.list_learnings()
