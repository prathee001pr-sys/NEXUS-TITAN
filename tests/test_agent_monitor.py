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
