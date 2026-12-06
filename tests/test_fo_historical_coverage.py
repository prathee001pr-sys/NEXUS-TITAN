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


def _full_session(root, plan, rising=False):
    from datetime import datetime, timedelta
    folder = root / "session"
    path = folder / "future/future.csv"
    lines = path.read_text().splitlines()
    start = datetime.fromisoformat(lines[1].split(",")[0])
    rows = [lines[0]]
    for i in range(375):
        fields = lines[1].split(",")
        fields[0] = (start + timedelta(minutes=i)).isoformat()
        if rising:
            price = 10000 + 5*i
            fields[6:10] = [f"{price//100}.{price%100:02d}"] * 4
        rows.append(",".join(fields))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    manifest = folder / "future.json"
    d = json.loads(manifest.read_text())
    d["declaration"]["expected_last"] = (start + timedelta(minutes=374)).isoformat()
    d["declaration"]["expected_sha256"] = sha(path)
    manifest.write_text(json.dumps(d), encoding="utf-8")
    plan["cases"][0]["manifest_sha256"][0] = sha(manifest)
    plan["research_profile"] = "session-oos"


@pytest.mark.parametrize("rising", [False, True])
def test_full_session_oos_counts(scenario, rising):
    root, plan = scenario
    _full_session(root, plan, rising)
    report = audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))
    result = report["session_oos"]
    counts = result["overall"]
    assert report["all_inspected_futures_minute_grids_structurally_verified"] is True
    assert counts["candidate_labels"] == 232
    assert counts["directional_predictions"] == (232 if rising else 0)
    assert counts["correct_directions"] == (232 if rising else 0)
    assert counts["hit_rate_bps_floor"] == (10000 if rising else None)
    assert counts["sessions_meeting_local_sample_floor"] == int(rising)
    assert result["by_underlying"]["NIFTY"] == counts
    assert result["by_underlying"]["BANKNIFTY"]["hit_rate_bps_floor"] is None
    assert result["real_market_performance_verified"] is False
    assert report["full_session_minute_grid_verified"] is False


def test_session_oos_rejects_partial_grid(scenario):
    root, plan = scenario
    plan["research_profile"] = "session-oos"
    with pytest.raises(ValueError, match="375"):
        audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))


def test_missing_session_oos_does_not_claim_complete(scenario, capsys):
    root, plan = scenario
    _full_session(root, plan, True)
    plan["expected"].append({"underlying": "BANKNIFTY", "session_date": "2026-11-02"})
    digest = save(root, plan)
    assert audit.main(["--root", str(root), "--manifest-sha256", digest]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["session_oos"]["all_declared_sessions_inspected"] is False
    assert result["session_oos"]["overall"]["sessions"] == 1
    assert result["live_trading_authorized"] is False


@pytest.mark.parametrize("profile", [True, None, "optimized"])
def test_unknown_research_profile_blocks(scenario, profile):
    root, plan = scenario
    plan["research_profile"] = profile
    with pytest.raises(ValueError, match="profile"):
        audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))


def test_oos_aggregation_uses_counts_not_session_average():
    def row(n, c):
        return {"directional_oos": {"directional_predictions": n, "correct_directions": c,
                                    "candidate_labels": 232, "sample_sufficient": n >= 100}}
    result = audit._summarize_oos([row(200, 100), row(1, 1), row(0, 0)])
    assert result["directional_predictions"] == 201
    assert result["correct_directions"] == 101
    assert result["hit_rate_bps_floor"] == 5024
    assert result["neutral_labels"] == 495
    assert result["sessions_meeting_local_sample_floor"] == 1


@pytest.mark.parametrize("field,value", [("correct_directions", 233), ("fold_count", True),
                                          ("live_trading_authorized", True), ("sample_sufficient", False)])
def test_oos_receipt_inconsistency_blocks(scenario, monkeypatch, field, value):
    root, plan = scenario
    _full_session(root, plan, True)
    original = audit.run_local_intake
    def changed(*args, **kwargs):
        report = original(*args, **kwargs)
        report["directional_oos"][field] = value
        return report
    monkeypatch.setattr(audit, "run_local_intake", changed)
    with pytest.raises(ValueError):
        audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))


def test_origin_regime_classification_fixed_and_context_independent():
    from decimal import Decimal, localcontext
    from nexus_titan.research.stage60_purged_oos import classify_origin_regime
    cases = (
        (["100", "101", "102", "103", "104"], "UP_TREND"),
        (["104", "103", "102", "101", "100"], "DOWN_TREND"),
        (["100", "101", "100", "101", "100"], "RANGE"),
        (["100"] * 5, "FLAT"),
        (["100.00000001", "100.00000002", "100.00000003",
          "100.00000004", "100.00000005"], "UP_TREND"),
    )
    with localcontext() as ctx:
        ctx.prec = 3
        for prices, expected in cases:
            assert classify_origin_regime(tuple(map(Decimal, prices))) == expected
    with pytest.raises(ValueError):
        classify_origin_regime((Decimal("NaN"),) * 5)


@pytest.mark.parametrize("rising", [False, True])
def test_regime_counts_reconcile_with_actual_session(scenario, rising):
    root, plan = scenario
    _full_session(root, plan, rising)
    report = audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))
    summary = report["session_oos"]["origin_regimes"]
    row = summary["overall"]["UP_TREND" if rising else "FLAT"]
    assert row["candidate_labels"] == 232
    assert row["directional_predictions"] == (232 if rising else 0)
    assert row["correct_directions"] == (232 if rising else 0)
    assert row["review_reason"] == ("NO_BELOW_HALF_FLAG" if rising else "NO_PREDICTIONS")
    assert summary["by_underlying"]["NIFTY"] == summary["overall"]
    assert summary["by_underlying"]["BANKNIFTY"]["FLAT"]["hit_rate_bps_floor"] is None
    assert summary["review_only"] is True
    assert summary["strategy_promotion_authorized"] is False


def test_regime_weakness_pooled_counts_and_sample_gate():
    from nexus_titan.research.stage60_purged_oos import REGIME_NAMES, summarize_regime_counts
    def record(n, correct):
        result = {name: dict(candidate_labels=0, directional_predictions=0,
                            correct_directions=0) for name in REGIME_NAMES}
        result["RANGE"] = dict(candidate_labels=n+2, directional_predictions=n,
                               correct_directions=correct)
        return result
    assert summarize_regime_counts([record(29, 0)])["RANGE"]["review_reason"] == "INSUFFICIENT_DIAGNOSTIC_SAMPLE"
    pooled = summarize_regime_counts([record(29, 0), record(11, 10)])["RANGE"]
    assert pooled["hit_rate_bps_floor"] == 2500
    assert pooled["neutral_labels"] == 4
    assert pooled["review_reason"] == "BELOW_HALF_CORRECT_REVIEW"
    assert summarize_regime_counts([record(30, 15)])["RANGE"]["review_reason"] == "NO_BELOW_HALF_FLAG"


@pytest.mark.parametrize("mutation", ["counts", "digest", "authority", "review"])
def test_corrupted_regime_receipt_blocks(scenario, monkeypatch, mutation):
    root, plan = scenario
    _full_session(root, plan, True)
    original = audit.run_local_intake
    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        regimes = result["directional_oos"]["origin_regimes"]
        if mutation == "counts":
            regimes["by_regime"]["UP_TREND"]["correct_directions"] -= 1
        elif mutation == "digest":
            regimes["oos_evidence_sha256"] = "0" * 64
        elif mutation == "authority":
            regimes["strategy_promotion_authorized"] = True
        else:
            regimes["by_regime"]["UP_TREND"]["review_reason"] = "PROMOTE"
        return result
    monkeypatch.setattr(audit, "run_local_intake", changed)
    with pytest.raises(ValueError):
        audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))


def _weakness_cohort(source, plan, target, date, mixed=False):
    from copy import deepcopy
    target.mkdir()
    shutil.copytree(source / "session", target / "session")
    plan = deepcopy(plan)
    plan["expected"][0]["session_date"] = date
    plan["cases"][0]["session_date"] = date
    folder = target / "session"
    path = folder / "future/future.csv"
    rows = path.read_text().replace("2026-11-02", date).splitlines()
    for i, row in enumerate(rows[1:]):
        fields = row.split(",")
        price = (10000 + 5*(i % 2)) if not mixed or i < 200 else (10000 + 5*(i-200))
        fields[6:10] = [f"{price//100}.{price%100:02d}"] * 4
        rows[i+1] = ",".join(fields)
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    future = folder / "future.json"
    data = json.loads(future.read_text().replace("2026-11-02", date))
    data["declaration"]["expected_sha256"] = sha(path)
    future.write_text(json.dumps(data), encoding="utf-8")
    options = folder / "options.json"
    data = json.loads(options.read_text().replace("2026-11-02", date))
    for row in data["snapshots"]:
        path = folder / "options" / row["filename"]
        path.write_text(path.read_text().replace("2026-11-02", date), encoding="utf-8")
        row["sha256"] = sha(path)
    options.write_text(json.dumps(data), encoding="utf-8")
    plan["cases"][0]["manifest_sha256"] = [sha(future), sha(options)]
    return save(target, plan)


@pytest.fixture
def weakness_cohorts(scenario):
    root, plan = scenario
    _full_session(root, plan)
    discovery = _weakness_cohort(root, plan, root / "discovery", "2026-11-02")
    validation = _weakness_cohort(root, plan, root / "validation", "2026-11-03", mixed=True)
    return root, discovery, validation


def test_weakness_review_actual_later_cohort(weakness_cohorts):
    from scripts.review_fo_weakness_hypotheses import run_review
    root, discovery, validation = weakness_cohorts
    result = run_review(root, discovery_directory="discovery", discovery_sha256=discovery,
                        validation_directory="validation", validation_sha256=validation)
    plan = result["discovery"]
    assert len(plan["hypotheses"]) == 1
    item = plan["hypotheses"][0]
    assert item["regime"] == "RANGE" and item["discovery_counts"]["correct_directions"] == 0
    row = result["comparisons"][0]
    assert row["hypothesis_sha256"] == item["hypothesis_sha256"]
    assert row["candidate_predictions"] >= 30 and row["removed_predictions"] >= 30
    assert row["baseline_predictions"] == row["candidate_predictions"] + row["removed_predictions"]
    assert row["review_status"] == "HIGHER_DIRECTIONAL_HIT_RATE_REVIEW"
    assert row["candidate_approved"] is False
    assert result["actual_pnl_verified"] is False and result["live_trading_authorized"] is False


def test_weakness_review_deterministic_discovery(weakness_cohorts):
    from scripts.review_fo_weakness_hypotheses import run_review
    root, discovery, _ = weakness_cohorts
    kwargs = dict(discovery_directory="discovery", discovery_sha256=discovery)
    plan = run_review(root, **kwargs)
    assert plan == run_review(root, **kwargs)
    assert len(plan["hypotheses"][0]["hypothesis_sha256"]) == 64
    assert plan["training_performed"] is False and plan["policy_change_authorized"] is False


def test_weakness_review_empty_predictions_is_data_task(scenario):
    from scripts.review_fo_weakness_hypotheses import build_hypotheses
    root, plan = scenario
    _full_session(root, plan)
    report = audit.inspect_historical_coverage(root, expected_sha256=save(root, plan))
    result = build_hypotheses(report)
    assert result["hypotheses"] == []
    assert result["data_review_tasks"][0]["reason"] == "NO_PREDICTIONS"


@pytest.mark.parametrize("fault", ["same_day", "reused_source", "missing", "authority", "different_market"])
def test_weakness_review_rejects_invalid_cohort(weakness_cohorts, fault):
    from scripts.review_fo_weakness_hypotheses import compare_hypotheses
    root, d, v = weakness_cohorts
    old = audit.inspect_historical_coverage(root / "discovery", expected_sha256=d)
    new = audit.inspect_historical_coverage(root / "validation", expected_sha256=v)
    if fault == "same_day":
        new["cases"][0]["session_date"] = old["cases"][0]["session_date"]
    elif fault == "reused_source":
        new["cases"][0]["futures_sha256"] = old["cases"][0]["futures_sha256"]
    elif fault == "missing":
        new["missing_sessions"] = [{"underlying": "NIFTY", "session_date": "2026-11-04"}]
    elif fault == "authority":
        new["strategy_promotion_authorized"] = True
    else:
        new["cases"][0]["underlying"] = "BANKNIFTY"
    with pytest.raises(ValueError):
        compare_hypotheses(old, new)


def test_weakness_review_no_retained_predictions_is_inconclusive(weakness_cohorts):
    from scripts.review_fo_weakness_hypotheses import compare_hypotheses
    from copy import deepcopy
    root, d, v = weakness_cohorts
    old = audit.inspect_historical_coverage(root / "discovery", expected_sha256=d)
    new = audit.inspect_historical_coverage(root / "validation", expected_sha256=v)
    new["cases"][0]["directional_oos"]["origin_regimes"]["by_regime"] = deepcopy(
        old["cases"][0]["directional_oos"]["origin_regimes"]["by_regime"])
    row = compare_hypotheses(old, new)["comparisons"][0]
    assert row["candidate_predictions"] == 0
    assert row["candidate_hit_rate_bps_floor"] is None
    assert row["review_status"] == "INSUFFICIENT_VALIDATION_SAMPLE"


def test_weakness_review_cli_sanitized_block(weakness_cohorts, capsys):
    from scripts.review_fo_weakness_hypotheses import main
    root, d, _ = weakness_cohorts
    assert main(["--root", str(root), "--discovery-directory", "discovery",
                 "--discovery-sha256", d, "--validation-directory", "../escape"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "BLOCKED" and result["broker_orders_transmitted"] == 0
    assert str(root) not in str(result)


def test_weakness_review_portable_runner(weakness_cohorts):
    import subprocess
    import sys
    from scripts.build_fo_runner import build
    from scripts.review_fo_weakness_hypotheses import run_review
    root, discovery, validation = weakness_cohorts
    app = root / "review.pyz"
    build(app)
    args = ["weakness-review", "--root", str(root), "--discovery-directory", "discovery",
            "--discovery-sha256", discovery, "--validation-directory", "validation",
            "--validation-sha256", validation]
    completed = subprocess.run([sys.executable, "-I", "-S", str(app), *args],
                               cwd=root, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    assert json.loads(completed.stdout) == run_review(
        root, discovery_directory="discovery", discovery_sha256=discovery,
        validation_directory="validation", validation_sha256=validation)


def _registered_cohorts(weakness_cohorts):
    from scripts.review_fo_weakness_hypotheses import run_registered_review
    root, d, v = weakness_cohorts
    schedule = root / "schedule.json"
    schedule.write_text(json.dumps({"schema": "titan.fo.registration-schedule.v1",
        "validation_sessions": [{"underlying": "NIFTY", "session_date": "2026-11-03"}]}), encoding="utf-8")
    registration = run_registered_review(root, discovery_directory="discovery",
        discovery_sha256=d, registration_name=schedule.name, registration_sha256=sha(schedule))
    file = root / "registration.json"
    file.write_text(json.dumps(registration), encoding="utf-8")
    return root, d, v, file, registration


def test_registered_review_exact_schedule(weakness_cohorts):
    from scripts.review_fo_weakness_hypotheses import run_registered_review
    root, d, v, file, registration = _registered_cohorts(weakness_cohorts)
    result = run_registered_review(root, discovery_directory="discovery", discovery_sha256=d,
        registration_name=file.name, registration_sha256=sha(file),
        validation_directory="validation", validation_sha256=v)
    assert result["registration_id"] == registration["registration_id"]
    assert result["registration_content_matches"] is True
    assert result["independent_registration_time_verified"] is False
    assert result["automatic_learning_authorized"] is False
    assert result["strategy_promotion_authorized"] is False
    assert result["broker_orders_transmitted"] == 0


@pytest.mark.parametrize("fault", ["digest", "hypotheses", "schedule", "authority", "boolean"])
def test_registered_review_rejects_changed_lineage(weakness_cohorts, fault):
    from scripts.review_fo_weakness_hypotheses import run_registered_review, build_registration
    root, d, v, file, registration = _registered_cohorts(weakness_cohorts)
    pin = sha(file)
    if fault == "digest":
        pin = "0" * 64
    elif fault == "hypotheses":
        registration["hypothesis_sha256"] = []
    elif fault == "schedule":
        report = audit.inspect_historical_coverage(root / "discovery", expected_sha256=d)
        registration = build_registration(report, [{"underlying": "NIFTY", "session_date": "2026-11-04"}])
    elif fault == "authority":
        registration["strategy_promotion_authorized"] = True
    else:
        registration["broker_orders_transmitted"] = False
    if fault != "digest":
        file.write_text(json.dumps(registration), encoding="utf-8")
        pin = sha(file)
    with pytest.raises(ValueError):
        run_registered_review(root, discovery_directory="discovery", discovery_sha256=d,
            registration_name=file.name, registration_sha256=pin,
            validation_directory="validation", validation_sha256=v)


@pytest.mark.parametrize("fault", ["same_day", "duplicate", "market", "empty"])
def test_registration_rejects_invalid_schedule(weakness_cohorts, fault):
    from scripts.review_fo_weakness_hypotheses import build_registration
    root, d, _ = weakness_cohorts
    report = audit.inspect_historical_coverage(root / "discovery", expected_sha256=d)
    schedule = [{"underlying": "NIFTY", "session_date": "2026-11-03"}]
    if fault == "same_day":
        schedule[0]["session_date"] = "2026-11-02"
    elif fault == "duplicate":
        schedule *= 2
    elif fault == "market":
        schedule[0]["underlying"] = "BANKNIFTY"
    else:
        schedule = []
    with pytest.raises(ValueError):
        build_registration(report, schedule)


def _memory_fixture(weakness_cohorts):
    root, d, v, registration, _ = _registered_cohorts(weakness_cohorts)
    experiment = root / "experiment"
    experiment.mkdir()
    shutil.copytree(root / "discovery", experiment / "discovery")
    shutil.copytree(root / "validation", experiment / "validation")
    shutil.copy2(registration, experiment / "registration.json")
    entry = {"directory": "experiment", "discovery_directory": "discovery",
             "discovery_sha256": d, "registration_name": "registration.json",
             "registration_sha256": sha(experiment / "registration.json"),
             "validation_directory": "validation", "validation_sha256": v}
    index = {"schema": "titan.fo.research-memory-index.v1", "entries": [entry]}
    return root, experiment, index


def _save_memory(root, index):
    path = root / "research-memory.json"
    path.write_text(json.dumps(index), encoding="utf-8")
    return sha(path)


def test_research_memory_rebuilds_registered_history(weakness_cohorts):
    from scripts.inspect_fo_research_memory import inspect_research_memory
    root, experiment, index = _memory_fixture(weakness_cohorts)
    pin = _save_memory(root, index)
    before = {str(p.relative_to(root)): sha(p) for p in experiment.rglob("*") if p.is_file()}
    report = inspect_research_memory(root, expected_sha256=pin)
    assert report == inspect_research_memory(root, expected_sha256=pin)
    assert report["registration_count"] == report["distinct_declared_validation_sessions"] == 1
    assert report["comparison_count"] == 1
    assert report["review_status_counts"] == {"HIGHER_DIRECTIONAL_HIT_RATE_REVIEW": 1}
    assert len(report["records"][0]["receipt_sha256"]) == 64
    assert report["automatic_learning_authorized"] is False
    assert report["strategy_promotion_authorized"] is False
    assert report["actual_market_performance_verified"] is False
    assert report["broker_orders_transmitted"] == 0
    assert before == {str(p.relative_to(root)): sha(p) for p in experiment.rglob("*") if p.is_file()}


@pytest.mark.parametrize("fault", ["index_pin", "duplicate_directory", "duplicate_registration",
                                   "reused_session", "registration_pin", "invalid_path"])
def test_research_memory_blocks_invalid_history(weakness_cohorts, fault):
    from scripts.inspect_fo_research_memory import inspect_research_memory
    root, experiment, index = _memory_fixture(weakness_cohorts)
    entry = index["entries"][0]
    if fault == "duplicate_directory":
        index["entries"].append(dict(entry))
    elif fault in ("duplicate_registration", "reused_session"):
        shutil.copytree(experiment, root / "second")
        second = dict(entry, directory="second")
        if fault == "reused_session":
            path = root / "second/registration.json"
            data = json.loads(path.read_text())
            data["registration_id"] = "1" * 64
            path.write_text(json.dumps(data), encoding="utf-8")
            second["registration_sha256"] = sha(path)
        index["entries"].append(second)
    elif fault == "registration_pin":
        entry["registration_sha256"] = "0" * 64
    elif fault == "invalid_path":
        entry["directory"] = "../escape"
    pin = _save_memory(root, index)
    with pytest.raises(ValueError):
        inspect_research_memory(root, expected_sha256=("0" * 64 if fault == "index_pin" else pin))


def test_research_memory_portable_runner(weakness_cohorts):
    import subprocess
    import sys
    from scripts.build_fo_runner import build
    from scripts.inspect_fo_research_memory import inspect_research_memory
    root, _, index = _memory_fixture(weakness_cohorts)
    pin = _save_memory(root, index)
    app = root / "memory.pyz"
    build(app)
    completed = subprocess.run([sys.executable, "-I", "-S", str(app), "research-memory",
                                "--root", str(root), "--index-sha256", pin],
                               cwd=root, capture_output=True, text=True, timeout=60)
    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    assert json.loads(completed.stdout) == inspect_research_memory(root, expected_sha256=pin)


# Multi-session calibration uses genuine local intake fixtures, not supplied scores.
def _calibration_cohort(root, source, plan, name, dates, mixed=False):
    from tempfile import TemporaryDirectory
    directory = root / name
    directory.mkdir()
    combined = {"schema": "titan.fo.historical-coverage.v1", "research_profile": "session-oos",
                "expected": [], "cases": []}
    for i, day in enumerate(dates):
        session_name = f"day{i}"
        with TemporaryDirectory(dir=root) as staging:
            child = Path(staging) / "single"
            _weakness_cohort(source, plan, child, day, mixed=mixed)
            single = json.loads((child / "coverage.json").read_text())
            (child / "session").rename(directory / session_name)
        case = single["cases"][0]
        case["directory"] = session_name
        combined["expected"].extend(single["expected"])
        combined["cases"].append(case)
    return save(directory, combined)


@pytest.fixture
def calibration_cohorts(scenario):
    root, plan = scenario
    _full_session(root, plan)
    d = _calibration_cohort(root, root, plan, "cal-fit", ["2026-11-02", "2026-11-03"])
    v = _calibration_cohort(root, root, plan, "cal-validation", ["2026-11-04", "2026-11-05"], mixed=True)
    schedule = root/"cal-schedule.json"
    schedule.write_text(json.dumps({"schema": "titan.fo.calibration-schedule.v1",
        "validation_sessions": [{"underlying": "NIFTY", "session_date": day}
                                for day in ("2026-11-04", "2026-11-05")]}))
    return root, d, v, sha(schedule)


def test_session_calibration_real_intake_and_restart(calibration_cohorts):
    from scripts.run_fo_session_calibration import run_fit, run_evaluate
    root, d, v, s = calibration_cohorts
    memory = root/"cal.sqlite"
    args = dict(discovery_directory="cal-fit", discovery_sha256=d,
                schedule_name="cal-schedule.json", schedule_sha256=s, memory=memory)
    first = run_fit(root, **args)
    assert first["added"] and first["plan"]["fit_sessions"] == 2
    assert first["plan"]["regime_rates"]
    assert not run_fit(root, **args)["added"]
    eval_args = dict(validation_directory="cal-validation", validation_sha256=v,
                     fit_id=first["fit_id"], fit_sha256=first["fit_sha256"], memory=memory)
    report = run_evaluate(root, **eval_args)
    assert report["added"] and len(report["daily"]) == 2
    assert report["pooled"]["matched_calls"] == sum(x["matched_calls"] for x in report["daily"].values())
    assert report["pooled"]["candidate_labels"] == 464
    assert report["pooled"]["directional_accuracy"] == (
        report["pooled"]["correct_directions"] / report["pooled"]["directional_calls"]
    )
    assert report["pooled"]["signal_coverage"] == report["pooled"]["directional_calls"] / 464
    assert not report["strategy_promotion_authorized"] and not report["paper_order_authorized"]
    replay = run_evaluate(root, **eval_args)
    assert not replay["added"] and replay["result_sha256"] == report["result_sha256"]
    with pytest.raises(ValueError, match="pin"):
        run_evaluate(root, **(eval_args | {"fit_sha256": "0"*64}))
    with pytest.raises(ValueError, match="schedule"):
        run_evaluate(root, **(eval_args | {"validation_directory": "cal-fit", "validation_sha256": d}))


def test_session_calibration_exact_matched_brier():
    from scripts.run_fo_session_calibration import _score
    plan = {"regime_rates": {"RANGE": [1, 10], "UP_TREND": [9, 10]}, "pooled_rate": [1, 2]}
    result = _score({"RANGE": {"directional_predictions": 30, "correct_directions": 0},
                     "UP_TREND": {"directional_predictions": 30, "correct_directions": 30}}, plan)
    assert result["outcome"] == "BEATS_POOLED_AND_NEUTRAL"
    assert result["fitted_brier"] == pytest.approx(.01)
    assert result["pooled_brier"] == .25
    result = _score({"RANGE": {"directional_predictions": 30, "correct_directions": 30}}, plan)
    assert result["outcome"] == "REJECT"
    result = _score({"RANGE": {"directional_predictions": 30, "correct_directions": 0},
                     "FLAT": {"directional_predictions": 31, "correct_directions": 0}}, plan)
    assert result["outcome"] == "INSUFFICIENT_COVERAGE"


def test_session_calibration_frozen_schedule_cannot_change(calibration_cohorts):
    from scripts.run_fo_session_calibration import run_fit
    root, d, _, s = calibration_cohorts
    args = dict(discovery_directory="cal-fit", discovery_sha256=d,
                schedule_name="cal-schedule.json", schedule_sha256=s, memory=root/"cal.sqlite")
    run_fit(root, **args)
    schedule = root/"cal-schedule.json"
    schedule.write_text(schedule.read_text().replace("2026-11-05", "2026-11-06"))
    with pytest.raises(ValueError, match="cannot be replaced"):
        run_fit(root, **(args | {"schedule_sha256": sha(schedule)}))


def test_session_calibration_cli_sanitizes_error(tmp_path, capsys):
    from scripts.run_fo_session_calibration import main
    assert main(["fit", "--root", str(tmp_path), "--memory", str(tmp_path/"mem.sqlite"),
                 "--discovery-directory", "../escape", "--discovery-sha256", "0"*64,
                 "--schedule-name", "schedule.json", "--schedule-sha256", "0"*64]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "BLOCKED" and str(tmp_path) not in str(result)


def test_session_calibration_portable_fit_pins_sources_and_later_bytes(calibration_cohorts, monkeypatch):
    import subprocess
    import sys
    from scripts import run_fo_session_calibration as calibration
    from scripts.build_fo_runner import build

    root, discovery, validation, _ = calibration_cohorts
    schedule = root / "cal-schedule.json"
    draft = json.loads(schedule.read_text())
    draft["validation_coverage_sha256"] = validation
    schedule.write_text(json.dumps(draft), encoding="utf-8")
    memory = root / "cal.sqlite"
    app = root / "calibration.pyz"
    build(app)
    fit = subprocess.run(
        [sys.executable, "-I", "-S", str(app), "session-calibration", "fit",
         "--root", str(root), "--memory", str(memory), "--discovery-directory", "cal-fit",
         "--discovery-sha256", discovery, "--schedule-name", schedule.name,
         "--schedule-sha256", sha(schedule)],
        cwd=root, capture_output=True, text=True, check=True, timeout=60,
    )
    receipt = json.loads(fit.stdout)
    assert receipt["plan"]["evaluator_sha256"] == calibration._evaluator_sha256()
    assert receipt["plan"]["discovery_support"]["RANGE"]["sessions"] == 2
    args = dict(validation_directory="cal-validation", validation_sha256=validation,
                fit_id=receipt["fit_id"], fit_sha256=receipt["fit_sha256"], memory=memory)
    with pytest.raises(ValueError, match="validation coverage pin"):
        calibration.run_evaluate(root, **(args | {"validation_sha256": "0" * 64}))
    result = calibration.run_evaluate(root, **args)
    assert result["validation_coverage_pinned_at_fit"] is True
    monkeypatch.setattr(calibration, "_evaluator_sha256", lambda: "0" * 64)
    with pytest.raises(ValueError, match="evaluator pin"):
        calibration.run_evaluate(root, **args)


def test_session_calibration_v1_receipts_are_replayable(calibration_cohorts):
    from scripts import run_fo_session_calibration as calibration
    from nexus_titan.self_improvement.engine import LearningStore

    root, discovery, validation, schedule_pin = calibration_cohorts
    memory = root / "cal.sqlite"
    current = calibration.run_fit(root, discovery_directory="cal-fit", discovery_sha256=discovery,
                                  schedule_name="cal-schedule.json", schedule_sha256=schedule_pin, memory=memory)
    legacy = {key: value for key, value in current["plan"].items() if key not in (
        "evaluator_sha256", "validation_coverage_pin", "discovery_support",
    )}
    legacy["schema"] = calibration.LEGACY_SCHEMA
    fit_id = calibration._digest([legacy["schema"], "fit", legacy["underlying"], legacy["discovery_sources"]])
    legacy["fit_id"] = fit_id
    assert calibration._save(LearningStore(memory), fit_id, calibration.FIT_TOPIC, legacy)
    args = dict(validation_directory="cal-validation", validation_sha256=validation, fit_id=fit_id,
                fit_sha256=calibration._digest(legacy), memory=memory)
    result = calibration.run_evaluate(root, **args)
    assert result["schema"] == calibration.LEGACY_SCHEMA
    assert "evaluator_sha256" not in result
    replay = calibration.run_evaluate(root, **args)
    assert not replay["added"] and replay["result_sha256"] == result["result_sha256"]


def test_historical_coverage_reads_pinned_parquet_future(scenario):
    import csv
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    root, coverage = scenario
    _full_session(root, coverage)
    futures = root / "session/future/future.csv"
    with futures.open(newline="", encoding="utf-8") as stream:
        bars = list(csv.DictReader(stream))
    parquet = futures.with_suffix(".parquet")
    pq.write_table(pa.Table.from_pylist(bars), parquet)
    manifest = root / "session/future.json"
    raw = json.loads(manifest.read_text())
    raw["declaration"].update(filename=parquet.name, expected_sha256=sha(parquet))
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    coverage["cases"][0]["manifest_sha256"][0] = sha(manifest)
    report = audit.inspect_historical_coverage(root, expected_sha256=save(root, coverage))
    assert report["status"] == "DECLARED_COVERAGE_STRUCTURAL_ONLY"
    assert report["cases"][0]["futures_sha256"] == sha(parquet)
    assert report["cases"][0]["directional_oos"]["candidate_labels"] == 232


def _cross_batch_index(root, discovery, validation):
    entries = [{"directory": name, "manifest_sha256": pin}
               for name, pin in (("discovery",discovery),("validation",validation))]
    expected = [{"underlying":"NIFTY","session_date":d} for d in ("2026-11-02","2026-11-03")]
    return {"schema":"titan.fo.cross-batch-coverage.v1","research_profile":"session-oos",
            "expected":expected,"batches":entries}


def _save_cross_batch(root, index):
    path = root/"coverage-index.json"
    path.write_text(json.dumps(index),encoding="utf-8")
    return sha(path)


def test_cross_batch_actual_session_aggregation(weakness_cohorts):
    from scripts.inspect_fo_cross_batch_coverage import run
    root, discovery, validation = weakness_cohorts
    idx = _cross_batch_index(root, discovery, validation)
    pin = _save_cross_batch(root, idx)
    report = run(root, expected_sha256=pin)
    assert report["status"] == "DECLARED_COVERAGE_STRUCTURAL_ONLY"
    assert report["inspected_sessions"] == 2
    assert report["by_underlying"]["NIFTY"]["directional"]["candidate_labels"] == 464
    assert report["by_underlying"]["BANKNIFTY"]["inspected"] == 0
    assert report["real_market_performance_verified"] is False
    assert report == run(root, expected_sha256=pin)


def test_cross_batch_unassigned_session_blocks_completion(weakness_cohorts):
    from scripts.inspect_fo_cross_batch_coverage import run
    root, discovery, validation = weakness_cohorts
    idx = _cross_batch_index(root, discovery, validation)
    idx["expected"].append({"underlying":"BANKNIFTY","session_date":"2026-11-03"})
    result = run(root, expected_sha256=_save_cross_batch(root, idx))
    assert result["status"] == "INCOMPLETE_DECLARED_COVERAGE"
    assert result["missing_sessions"] == result["unassigned_sessions"] == idx["expected"][-1:]


@pytest.mark.parametrize("fault",["overlap","pin","profile","changed-data"])
def test_cross_batch_rejects_bad_evidence(weakness_cohorts,fault):
    from scripts.inspect_fo_cross_batch_coverage import run
    root, discovery, validation = weakness_cohorts
    idx = _cross_batch_index(root, discovery, validation)
    if fault == "overlap":
        shutil.copytree(root/"discovery",root/"copy")
        manifest = root/"copy"/"coverage.json"
        manifest.write_bytes(manifest.read_bytes()+b"\n")
        idx["batches"][1] = {"directory":"copy","manifest_sha256":sha(manifest)}
    elif fault == "pin":
        idx["batches"][1]["manifest_sha256"] = "0"*64
    elif fault == "profile":
        idx["research_profile"] = "structural"
    else:
        path = root/"validation/session/future/future.csv"
        path.write_bytes(path.read_bytes()+b"changed")
    with pytest.raises(ValueError):
        run(root, expected_sha256=_save_cross_batch(root, idx))
