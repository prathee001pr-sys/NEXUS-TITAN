import pytest
from nexus_titan.research_report_store import ResearchReportStore

def test_roundtrip(tmp_path):
    store = ResearchReportStore(tmp_path)
    report = {"research_only": True, "rows": list(range(30000))}
    first = store.put(report)
    assert first["bytes"] > 65536
    assert store.put(report) == first
    assert store.get(first["sha256"]) == report
    assert len(list(tmp_path.iterdir())) == 1

def test_tamper(tmp_path):
    store = ResearchReportStore(tmp_path)
    ref = store.put({"value": 1})
    (tmp_path / (ref["sha256"] + ".json")).write_text("{}")
    with pytest.raises(ValueError, match="integrity"):
        store.get(ref["sha256"])

def test_limits(tmp_path):
    store = ResearchReportStore(tmp_path, max_bytes=20)
    with pytest.raises(ValueError):
        store.put({"value": "x" * 100})
    with pytest.raises(ValueError):
        store.get("../secret")
    with pytest.raises(ValueError):
        store.put({"value": float("nan")})
    assert not list(tmp_path.iterdir())
