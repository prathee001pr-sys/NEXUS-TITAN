"""Coverage integration tests using the bundled fabricated quote-replay data."""
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from scripts import inspect_fo_historical_coverage as audit

ROOT = Path(__file__).resolve().parents[1]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(root, plan):
    path = root / "coverage.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    return sha(path)


@pytest.fixture
def scenario(tmp_path):
    session = tmp_path / "session"
    shutil.copytree(ROOT / "examples/fo_quote_replay", session)
    identity = {"underlying": "NIFTY", "session_date": "2026-11-02"}
    case = {**identity, "directory": "session",
            "intake_sha256": sha(session / "intake.json"),
            "manifest_sha256": [sha(session / "future.json"), sha(session / "options.json")]}
    plan = {"schema": "titan.fo.historical-coverage.v1", "expected": [identity], "cases": [case]}
    return tmp_path, plan


def test_real_fixture_repeated_read_only(scenario):
    root, plan = scenario
    digest = save(root, plan)
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    report = audit.inspect_historical_coverage(root, expected_sha256=digest)
    assert report == audit.inspect_historical_coverage(root, expected_sha256=digest)
    assert report["status"] == "DECLARED_COVERAGE_STRUCTURAL_ONLY"
    assert report["inspected_sessions"] == 1
    assert report["cases"][0]["futures_bars"] == 4
    assert all(report[k] is False for k in audit._FLAGS)
    assert report["full_session_minute_grid_verified"] is False
    assert report["broker_orders_transmitted"] == 0
    assert before == {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_missing_session_is_not_success(scenario, capsys):
    root, plan = scenario
    plan["expected"].append({"underlying": "BANKNIFTY", "session_date": "2026-11-02"})
    digest = save(root, plan)
    assert audit.main(["--root", str(root), "--manifest-sha256", digest]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "INCOMPLETE_DECLARED_COVERAGE"
    assert report["missing_sessions"] == [plan["expected"][1]]
    assert report["by_underlying"]["BANKNIFTY"] == {"expected": 1, "inspected": 0, "missing": 1}


def test_empty_case_collection_is_incomplete(scenario):
    root, plan = scenario
    plan["cases"] = []
    report = audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))
    assert report["inspected_sessions"] == 0
    assert report["status"] == "INCOMPLETE_DECLARED_COVERAGE"


@pytest.mark.parametrize("kind", ["duplicate_expected", "duplicate_case", "unknown_case", "bad_path",
                                  "bad_pin", "bad_manifest_pin", "bad_market", "wrong_date",
                                  "extra_field", "bad_expected_type", "too_many_cases"])
def test_reject_invalid_declarations(scenario, kind):
    root, plan = scenario
    case = plan["cases"][0]
    if kind == "duplicate_expected":
        plan["expected"] *= 2
    elif kind == "duplicate_case":
        plan["cases"] *= 2
    elif kind == "unknown_case":
        case["underlying"] = "BANKNIFTY"
    elif kind == "bad_path":
        case["directory"] = "../session"
    elif kind == "bad_pin":
        case["intake_sha256"] = "0" * 64
    elif kind == "bad_manifest_pin":
        case["manifest_sha256"][0] = "0" * 64
    elif kind == "bad_market":
        plan["expected"][0]["underlying"] = "SENSEX"
    elif kind == "wrong_date":
        plan["expected"][0]["session_date"] = case["session_date"] = "2026-11-03"
    elif kind == "extra_field":
        case["ignored"] = True
    elif kind == "bad_expected_type":
        plan["expected"] = {}
    else:
        plan["cases"] *= 13
    with pytest.raises((ValueError, OSError)):
        audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))


def test_wrong_outer_pin(scenario):
    root, plan = scenario
    save(root, plan)
    with pytest.raises(ValueError, match="digest mismatch"):
        audit.inspect_historical_coverage(root, expected_sha256="0" * 64)


def test_linked_case_rejected(scenario):
    root, plan = scenario
    (root / "linked").symlink_to(root / "session", target_is_directory=True)
    plan["cases"][0]["directory"] = "linked"
    with pytest.raises(ValueError):
        audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))


def test_changed_source_after_first_pass(scenario, monkeypatch):
    root, plan = scenario
    original = audit.run_local_intake
    def changed(*args, **kwargs):
        report = original(*args, **kwargs)
        path = root / "session/future/future.csv"
        path.write_bytes(path.read_bytes() + b"changed")
        return report
    monkeypatch.setattr(audit, "run_local_intake", changed)
    with pytest.raises(ValueError):
        audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))


def test_outer_manifest_mutation_detected(scenario, monkeypatch):
    root, plan = scenario
    digest = save(root, plan)
    original = audit.run_local_intake
    def changed(*args, **kwargs):
        report = original(*args, **kwargs)
        (root / "coverage.json").write_text("{}", encoding="utf-8")
        return report
    monkeypatch.setattr(audit, "run_local_intake", changed)
    with pytest.raises(ValueError, match="manifest changed"):
        audit.inspect_historical_coverage(root, expected_sha256=digest)


def test_reused_directory_rejected(scenario):
    root, plan = scenario
    other = {"underlying": "BANKNIFTY", "session_date": "2026-11-02"}
    plan["expected"].append(other)
    plan["cases"].append({**plan["cases"][0], **other})
    with pytest.raises(ValueError, match="directory"):
        audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))


def test_cli_bad_manifest_does_not_echo_private_path(tmp_path, capsys):
    assert audit.main(["--root", str(tmp_path), "--manifest-sha256", "0" * 64]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "BLOCKED"
    assert str(tmp_path) not in str(report)
    assert report["broker_orders_transmitted"] == 0
