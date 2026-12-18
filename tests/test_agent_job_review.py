import json, sqlite3, hashlib
from contextlib import closing
import pytest
from scripts import agent_job_review as a
from scripts.research_runtime import check


def sql(h, q, args=()):
    with closing(sqlite3.connect(h / "queue.sqlite")) as db:
        with db:
            db.execute(q, args)


@pytest.fixture
def home(tmp_path):
    check(tmp_path)
    assert a.review(tmp_path)["state"] == "NO_JOB"
    sql(tmp_path, "UPDATE research_jobs SET request_key='android-local'")
    (tmp_path / "service.key").unlink()
    return tmp_path


def test_replay(home):
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    r = a.review(home)
    assert r["state"] == "REPLAY_MATCH" and not r["production_verified"]
    assert r["broker_orders_transmitted"] == 0
    assert sum(r["self_analysis"].values()) == 32
    for side in ("CE", "PE"):
        c = r["contracts"][side]
        assert sum(c["analyst"].values()) == 61
        assert c["stress_vetoes"] == c["analyst"]["BUY"] > 0
    assert before == {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}


@pytest.mark.parametrize("state", ["failed", "cancelled", "running", "queued"])
def test_no_fallback(home, state):
    sql(
        home,
        "INSERT INTO research_jobs (id,request_key,kind,dataset,state,created) VALUES(?, 'android-other','contract_batch','synthetic',?,9999999999)",
        ("a" * 32, state),
    )
    assert a.review(home)["state"] == state.upper()


@pytest.mark.parametrize("file", ["inputs/synthetic", "catalog.json", "reports"])
def test_corruption(home, file):
    path = home / file
    if path.is_dir():
        path = next(path.glob("*.json"))
    path.write_bytes(b"{}")
    with pytest.raises(ValueError):
        a.review(home)


def test_fake_digest(home):
    path = next((home / "reports").glob("*.json"))
    report = json.loads(path.read_bytes())
    report["bars"] = 0
    data = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(data).hexdigest()
    (path.parent / (digest + ".json")).write_bytes(data)
    result = json.loads(a.latest(home)[3])
    result.update(report_sha256=digest, report_ref=dict(sha256=digest, bytes=len(data)))
    sql(home, "UPDATE research_jobs SET result=?", (json.dumps(result),))
    with pytest.raises(ValueError, match="replay"):
        a.review(home)


def test_queue_changed(home, monkeypatch):
    old = a.latest(home)
    snapshots = iter([old, None])
    monkeypatch.setattr(a, "latest", lambda h: next(snapshots))
    with pytest.raises(ValueError, match="changed"):
        a.review(home)


def test_risk_escape(home, monkeypatch):
    original = a.MetaAgentCoordinator.process_cycle

    def wrong(*args, **kwargs):
        r = original(*args, **kwargs)
        if r["action"] == "VETO":
            r["action"] = "BUY"
        return r

    monkeypatch.setattr(a.MetaAgentCoordinator, "process_cycle", wrong)
    with pytest.raises(ValueError, match="veto"):
        a.review(home)
