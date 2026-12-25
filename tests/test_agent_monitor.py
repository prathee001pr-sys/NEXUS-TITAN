import json, time, subprocess
from datetime import datetime, timezone
from types import SimpleNamespace
import pytest
from scripts import agent_monitor as m


def report():
    return dict(
        time_utc=datetime.now(timezone.utc).isoformat(),
        checks=dict.fromkeys(m.CHECKS, True),
        role_policy=dict.fromkeys(m.SPECIALIST_ROLES, True),
        specialists=m.EXPECTED.copy(),
        passed=True,
        synthetic=True,
        production_verified=False,
    )


@pytest.mark.parametrize("key", list(report()))
def test_missing(key):
    r = report()
    del r[key]
    assert not m.valid(r, time.time())


@pytest.mark.parametrize(
    "key,value",
    [
        ("passed", 1),
        ("synthetic", False),
        ("production_verified", True),
        ("specialists", {}),
        ("time_utc", "2999-01-01T00:00:00+00:00"),
        ("time_utc", "2020-01-01"),
    ],
)
def test_invalid(key, value):
    assert not m.valid(report() | {key: value}, time.time())


@pytest.mark.parametrize("field", ["checks", "role_policy", "specialists"])
def test_missing_entry(field):
    r = report()
    r[field].popitem()
    assert not m.valid(r, time.time())


def test_failure_and_recovery(tmp_path, monkeypatch):
    d = tmp_path / "private"
    assert m.status(d, time.time()) == "MISSING"

    def ok(*args, **kwargs):
        assert m.status(d, time.time()) == "RUNNING"
        return SimpleNamespace(stdout=json.dumps(report()))

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("probe", 90)

    for fn, state in [
        (ok, "PASS"),
        (timeout, "TIMEOUT"),
        (lambda *a, **k: SimpleNamespace(stdout='{"x":1,"x":2}'), "FAILED"),
        (ok, "PASS"),
    ]:
        monkeypatch.setattr(m.subprocess, "run", fn)
        assert m.run(d) == m.status(d, time.time()) == state
    assert m.status(d, time.time() + 1201) == "STALE"
    assert m.status(d, time.time() - 10) == "INVALID"
    with (d / "probe.lock").open() as f:
        m.fcntl.flock(f, m.fcntl.LOCK_EX)
        assert m.run(d) == "BUSY"


def test_private(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    (d / "latest.json").symlink_to(tmp_path / "other")
    assert m.status(d, time.time()) == "INVALID"
    d.chmod(0o755)
    with pytest.raises(ValueError):
        m.run(d)


def test_real(tmp_path):
    d = tmp_path / "d"
    assert m.run(d) == "PASS"
    assert m.status(d, time.time()) == "PASS"


def test_lifecycle(tmp_path, monkeypatch):
    d = tmp_path / "test"

    def fail(*args, **kw):
        r = report()
        r["specialists"]["LEARNING_MEMORY"] = "UNSAFE PRIVATE ERROR"
        del r["specialists"]["SELF_ANALYSIS"]
        r["passed"] = False
        raise subprocess.CalledProcessError(1, "test", output=json.dumps(r).encode())

    monkeypatch.setattr(m.subprocess, "run", fail)
    assert m.run(d) == "FAILED"
    assert "PRIVATE" not in (d / "history.json").read_text()

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired("test", 1)

    monkeypatch.setattr(m.subprocess, "run", timeout)
    assert m.run(d) == "TIMEOUT"
    monkeypatch.setattr(
        m.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout=json.dumps(report())),
    )
    assert m.run(d) == "PASS"
    summary = m.summarize(d, time.time())
    assert summary["samples"] == 3 and len(summary["lanes"]) == 29
    for k in ["LEARNING_MEMORY", "SELF_ANALYSIS"]:
        row = summary["lanes"][k]
        assert row["failures"] == row["recoveries"] == row["unknown"] == 1
    assert summary["lanes"]["QUALITY_ASSURANCE"]["failures"] == 0
    assert m.summarize(d, time.time() + 1300)["current"] == "STALE"


@pytest.mark.parametrize("bad", [{}, [{}], None, False, [{"state": "PASS"}]])
def test_corrupt_history(tmp_path, monkeypatch, bad):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    m.write(d, bad, "history.json")
    monkeypatch.setattr(
        m.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout=json.dumps(report())),
    )
    assert m.run(d) == "FAILED"
    assert m.status(d, time.time()) == "FAILED"
    assert json.loads((d / "history.json").read_text()) == bad


def test_rollover(tmp_path, monkeypatch):
    d = tmp_path / "new"
    monkeypatch.setattr(m, "WINDOW", 3)
    monkeypatch.setattr(
        m.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(stdout=json.dumps(report())),
    )
    for _ in range(5):
        assert m.run(d) == "PASS"
    assert len(m.history(d)) == 3
    assert (d / "history.json").stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("raw", [None, b"[]", b'{"time_utc":"bad"}', b'{"x":1,"x":2}'])
def test_unknown(raw):
    assert set(m.evidence(raw, 0, time.time()).values()) == {"UNKNOWN"}
