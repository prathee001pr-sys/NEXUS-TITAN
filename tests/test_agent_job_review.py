from scripts import agent_auto_review as auto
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


def add(home, i, state="succeeded"):
    sql(
        home,
        """INSERT INTO research_jobs (id,request_key,kind,dataset,state,created,pin,result,attempts)
        SELECT ?,?,kind,dataset,?,created+?,pin,result,attempts FROM research_jobs WHERE request_key='android-local'""",
        (f"{i:032x}", f"android-{i}", state, i),
    )


def test_backlog(home):
    d = home / "audit-test"
    for i in range(1, 10):
        add(home, i)
    first = auto.sweep(home, d)
    assert (
        first["new_reviews"] == 8
        and first["backlog"] == 2
        and first["latest_review"] is None
    )
    second = auto.sweep(home, d)
    assert second["new_reviews"] == 2 and second["previous_matches"] == 8
    assert second["latest_review"]["state"] == "REPLAY_MATCH"
    again = auto.sweep(home, d)
    assert again["new_reviews"] == 0 and again["previous_matches"] == 10
    assert again["latest_review"] == second["latest_review"]


@pytest.mark.parametrize("state", ["failed", "running", "queued", "cancelled"])
def test_auto_no_stale(home, state):
    add(home, 1, state)
    r = auto.sweep(home, home / "audit-test")
    assert (
        r["latest_state"] == state
        and r["latest_review"] is None
        and r["new_reviews"] == 1
    )


def test_retry(home, monkeypatch):
    add(home, 1)
    d = home / "audit-test"
    real = auto.review
    calls = []

    def bad(h, k):
        if k == f"{1:032x}":
            calls.append(k)
            raise ValueError("do not persist raw errors")
        return real(h, k)

    monkeypatch.setattr(auto, "review", bad)
    for _ in range(4):
        r = auto.sweep(home, d)
        assert r["blocked"] == 1 and r["latest_review"] is None
    assert len(calls) == 3 and r["previous_matches"] == 1
    assert b"do not persist" not in (d / "reviews.sqlite").read_bytes()


def test_recovery(home, monkeypatch):
    d = home / "audit-test"
    with monkeypatch.context() as patch:
        patch.setattr(auto, "review", lambda *args: {})
        assert auto.sweep(home, d)["blocked"] == 1
    assert auto.sweep(home, d)["new_reviews"] == 1
    assert auto.sweep(home, d)["blocked"] == 0


def test_lock_and_tamper(home):
    d = home / "audit-test"
    auto.sweep(home, d)
    with auto.closing_lock(d), pytest.raises(BlockingIOError):
        auto.sweep(home, d)
    sql(home, "UPDATE research_jobs SET pin='changed'")
    with pytest.raises(ValueError):
        auto.sweep(home, d)


def test_empty(home):
    sql(home, "DELETE FROM research_jobs")
    assert auto.sweep(home, home / "audit-test")["latest_state"] == "empty"
