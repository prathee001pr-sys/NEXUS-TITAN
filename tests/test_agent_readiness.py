from types import SimpleNamespace
import pytest
from scripts import agent_readiness as a


@pytest.mark.parametrize(
    "fault", ["missing", "duplicate", "unexpected", "error", "promoted", "idle"]
)
def test_roster(fault):
    rows = [SimpleNamespace(agent_id=k, status=v) for k, v in a.EXPECTED.items()]
    assert a.inspect_cycle(rows)[1]
    if fault == "missing":
        rows.pop()
    if fault == "duplicate":
        rows.append(rows[0])
    if fault == "unexpected":
        rows[1].agent_id = "NEW"
    if fault == "error":
        rows[0].status = "ERROR"
    if fault == "promoted":
        rows[-1].status = "PROMOTED"
    if fault == "idle":
        rows[3].status = "IDLE"
    assert not a.inspect_cycle(rows)[1]


def test_isolated(monkeypatch, tmp_path):
    live = tmp_path / "runtime"
    live.mkdir()
    (live / "catalog.json").write_text("untouched")
    monkeypatch.setenv("TITAN_RESEARCH_HOME", str(live))
    r = a.probe()
    assert r["passed"] and not r["production_verified"] and r["synthetic"]
    assert len(r["specialists"]) == 12 and len(r["role_policy"]) == 8
    assert [x.read_text() for x in live.iterdir()] == ["untouched"]


def test_bad_matrix(monkeypatch):
    monkeypatch.setattr(a, "consensus_matrix", lambda: [])
    r = a.probe()
    assert not r["passed"] and not r["checks"]["consensus"]
    assert r["specialists"]["QUALITY_ASSURANCE"] == "INCOMPLETE_OR_FAILED"
