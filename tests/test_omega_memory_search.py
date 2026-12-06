"""Regression tests for bounded result retrieval, including Unicode and older rows."""
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore


def test_memory_search_preserves_unicode_cross_field_and_recency(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    records = [
        LearningRecord("a", "Straße", "Alpha", "source", "2025-01-01T00:00:00Z",
                       0.0, "fixture", ("research",)),
        LearningRecord("b", "STRASSE", "alpha", "source", "2025-01-01T00:00:00Z",
                       0.0, "fixture", ("research",)),
        LearningRecord("c", "unrelated", "text", "source", "2025-02-01T00:00:00Z",
                       0.0, "fixture", ("research",)),
    ]
    store.add_learnings_once(records)
    assert store.search_learnings("strasse alpha", limit=2) == [records[1], records[0]]
    assert store.search_learnings("STRASSE ALPHA", limit=1) == [records[1]]
    assert store.search_learnings("source research") == [records[2], records[1], records[0]]


def test_recency_index_supports_order_without_temp_sort(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    with store._connect() as db:
        plan = db.execute("EXPLAIN QUERY PLAN SELECT * FROM learnings "
                          "ORDER BY learned_at DESC, learning_id DESC").fetchall()
    assert any("idx_learnings_recency" in row["detail"] for row in plan)
    assert not any("TEMP B-TREE" in row["detail"] for row in plan)
