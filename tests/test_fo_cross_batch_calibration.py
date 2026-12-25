"""Exercise real intake and calibration on explicitly fabricated F&O sessions."""
import csv
from decimal import Decimal
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from scripts import run_fo_cross_batch_calibration as calibration
from scripts import inspect_fo_cross_batch_coverage as cross_batch
from scripts.inspect_fo_cross_batch_coverage import run as inspect
from nexus_titan.self_improvement.agents import EvolutionAgentContext, LearningMemoryAgent
from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine

QA = runpy.run_path(str(Path(__file__).with_name("test_fo_historical_coverage.py")))


def index(parent, source, plan, days):
    parent.mkdir()
    batches = []
    expected = []
    for i, (day, shift, mixed) in enumerate(days):
        batch = parent / f"batch{i}"
        pin = QA["_weakness_cohort"](source, plan, batch, day, mixed=mixed)
        manifest = batch / "coverage.json"
        definition = json.loads(manifest.read_text())
        if shift:
            futures = batch / "session/future/future.csv"
            with futures.open(newline="") as stream:
                reader = csv.DictReader(stream)
                rows = list(reader)
                fields = reader.fieldnames
            for row in rows:
                for field in ("open", "high", "low", "close"):
                    row[field] = str(Decimal(row[field]) + Decimal(shift))
            with futures.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            declared = batch / "session/future.json"
            data = json.loads(declared.read_text())
            data["declaration"]["expected_sha256"] = QA["sha"](futures)
            declared.write_text(json.dumps(data))
            definition["cases"][0]["manifest_sha256"][0] = QA["sha"](declared)
            pin = QA["save"](batch, definition)
        expected.extend(definition["expected"])
        batches.append({"directory": batch.name, "manifest_sha256": pin})
    return QA["_save_cross_batch"](parent, {"schema": "titan.fo.cross-batch-coverage.v1",
        "research_profile": "session-oos", "expected": expected, "batches": batches})


@pytest.fixture
def cohorts(tmp_path):
    source, plan = QA["scenario"].__wrapped__(tmp_path)
    QA["_full_session"](source, plan)
    discovery, later = tmp_path / "discovery", tmp_path / "later"
    discovery_pin = index(discovery, source, plan, (
        ("2026-11-02", None, False), ("2026-11-03", "0.05", False),
    ))
    return source, plan, discovery, later, discovery_pin


def test_cross_batch_calibration_freeze_real_portable_fit_and_replay(cohorts):
    from scripts.build_fo_runner import build

    source, plan, discovery, later, discovery_pin = cohorts
    later_pin = index(later, source, plan, (
        ("2026-11-04", "0.10", True), ("2026-11-05", "0.15", True),
    ))
    memory = source / "calibration.sqlite"
    runner = source / "runner.pyz"
    build(runner)
    completed = subprocess.run(
        [sys.executable, "-I", "-S", str(runner), "cross-batch-calibration", "fit",
         "--root", str(discovery), "--memory", str(memory), "--discovery-sha256", discovery_pin,
         "--holdout-sha256", later_pin, "--underlying", "NIFTY"],
        cwd=source, capture_output=True, text=True, check=True, timeout=60,
    )
    fit = json.loads(completed.stdout)
    assert fit["plan"]["declared_dataset_class"] == "SYNTHETIC_SMOKE_FIXTURE"
    assert fit["plan"]["fit_sessions"] == 2 and fit["plan"]["fit_calls"] > 0
    args = dict(holdout_sha256=later_pin, fit_id=fit["fit_id"], fit_sha256=fit["fit_sha256"], memory=memory)
    result = calibration.run_evaluate(later, **args)
    assert result["pooled"]["candidate_labels"] == 464
    assert result["underlying"] == "NIFTY" and result["independent_test_verified"] is False
    assert result["paper_order_authorized"] is False
    again = calibration.run_evaluate(later, **args)
    assert again["result_sha256"] == result["result_sha256"] and not again["added"]
    context = EvolutionAgentContext(TitanEvolveEngine(LearningStore(memory)),
                                    payload={"memory_query": calibration.RESULT_TOPIC})
    outcome = LearningMemoryAgent().run(context)
    assert outcome.status == "COMPLETED"
    assert context.shared["memory_references"] == [result["result_id"]]
    assert LearningStore(memory).get_learning(result["result_id"]).confidence == 0.0
    with pytest.raises(ValueError, match="pin"):
        calibration.run_evaluate(later, **(args | {"holdout_sha256": "0" * 64}))
    with pytest.raises(ValueError, match="selected market"):
        calibration.run_fit(discovery, discovery_sha256=discovery_pin,
                            holdout_sha256=later_pin, underlying="BANKNIFTY", memory=memory)


def test_cross_batch_training_rejects_redated_duplicate_within_index(cohorts):
    source, plan, _, later, _ = cohorts
    later_pin = index(later, source, plan, (
        ("2026-11-04", None, False), ("2026-11-05", None, False),
    ))
    assert inspect(later, expected_sha256=later_pin)["inspected_sessions"] == 2
    with pytest.raises(ValueError, match="price series reused"):
        inspect(later, expected_sha256=later_pin, include_training_cases=True)


def test_cross_batch_training_normalizes_once_but_rechecks_every_batch(cohorts, monkeypatch):
    _, _, discovery, _, pin = cohorts
    fingerprint = cross_batch._training_fingerprint
    audit = cross_batch.inspect_historical_coverage
    observed = []
    def fingerprint_once(*args):
        observed.append("fingerprint")
        return fingerprint(*args)
    def audit_again(*args, **kwargs):
        observed.append("audit")
        return audit(*args, **kwargs)
    monkeypatch.setattr(cross_batch, "_training_fingerprint", fingerprint_once)
    monkeypatch.setattr(cross_batch, "inspect_historical_coverage", audit_again)
    report = inspect(discovery, expected_sha256=pin, include_training_cases=True)
    assert len(report["training_cases"]) == 2
    assert observed == ["audit", "audit", "fingerprint", "fingerprint", "audit", "audit"]


def test_cross_batch_training_rejects_redated_discovery_reuse(cohorts):
    source, plan, discovery, later, discovery_pin = cohorts
    later_pin = index(later, source, plan, (
        ("2026-11-04", None, False), ("2026-11-05", "0.15", True),
    ))
    memory = source / "learning.sqlite"
    fit = calibration.run_fit(discovery, discovery_sha256=discovery_pin,
                              holdout_sha256=later_pin, underlying="NIFTY", memory=memory)
    with pytest.raises(ValueError, match="discovery source reuse"):
        calibration.run_evaluate(later, holdout_sha256=later_pin, fit_id=fit["fit_id"],
                                 fit_sha256=fit["fit_sha256"], memory=memory)


@pytest.mark.parametrize("fault", ["authority", "calls", "pooled", "probability", "support",
                                    "duplicate-date", "duplicate-source", "target", "bool-count"])
def test_invalid_frozen_fit_rejected_even_with_recomputed_content_hash(cohorts, fault, monkeypatch):
    from copy import deepcopy
    source, plan, discovery, later, discovery_pin = cohorts
    later_pin = index(later, source, plan, (
        ("2026-11-04","0.10",True), ("2026-11-05","0.15",True),
    ))
    memory = source/"learning.sqlite"
    fit = calibration.run_fit(discovery, discovery_sha256=discovery_pin,
                              holdout_sha256=later_pin, underlying="NIFTY", memory=memory)
    changed = deepcopy(fit["plan"])
    regime = next(iter(changed["regime_rates"]))
    if fault == "authority":
        changed["paper_order_authorized"] = True
    elif fault == "calls":
        changed["fit_calls"] += 1
    elif fault == "pooled":
        changed["pooled_rate"][0] += 1
    elif fault == "probability":
        changed["regime_rates"][regime][0] = changed["regime_rates"][regime][1]
    elif fault == "support":
        changed["regime_support_sessions"][regime] = 1
    elif fault == "duplicate-date":
        changed["discovery_sources"][1]["session_date"] = changed["discovery_sources"][0]["session_date"]
    elif fault == "duplicate-source":
        changed["discovery_sources"][1]["futures_sha256"] = changed["discovery_sources"][0]["futures_sha256"]
    elif fault == "target":
        changed["target"] = "OPTION_PROFIT"
    else:
        changed["fit_sessions"] = True
    pin = calibration._digest(changed)
    with LearningStore(memory)._connect() as db:
        db.execute("UPDATE learnings SET content=?, source=? WHERE learning_id=?",
                   (calibration._json(changed), pin, fit["fit_id"]))
    monkeypatch.setattr(calibration,"_market_cases",lambda *a,**k:pytest.fail("invalid plan must block before holdout"))
    with pytest.raises(ValueError):
        calibration.run_evaluate(later, holdout_sha256=later_pin, fit_id=fit["fit_id"],
                                 fit_sha256=pin,memory=memory)


def test_holdout_consumption_blocks_other_fit_and_rolls_back_result(cohorts):
    source, plan, discovery, later, discovery_pin = cohorts
    later_pin = index(later, source, plan, (
        ("2026-11-04","0.10",True), ("2026-11-05","0.15",True),
    ))
    other = source/"other-discovery"
    other_pin = index(other, source, plan, (
        ("2026-11-02","0.20",False), ("2026-11-03","0.25",False),
    ))
    memory = source/"learning.sqlite"
    def fit(root,pin):
        return calibration.run_fit(root, discovery_sha256=pin,
            holdout_sha256=later_pin,underlying="NIFTY",memory=memory)
    a,b = fit(discovery,discovery_pin),fit(other,other_pin)
    def evaluate(f):
        return calibration.run_evaluate(later,holdout_sha256=later_pin,
            fit_id=f["fit_id"],fit_sha256=f["fit_sha256"],memory=memory)
    first = evaluate(a)
    assert first["added"]
    assert not evaluate(a)["added"]
    with pytest.raises(ValueError,match="Holdout consumption"):
        evaluate(b)
    store = LearningStore(memory)
    assert len(store.list_learnings(calibration.HOLDOUT_TOPIC)) == 4
    assert store.get_learning(calibration._digest([calibration.SCHEMA,"result",b["fit_id"]])) is None
    assert len(store.list_learnings(calibration.RESULT_TOPIC)) == 1


@pytest.mark.parametrize("alias",["date","series"])
def test_holdout_keys_catch_overlap_and_are_market_specific(tmp_path,alias):
    store = LearningStore(tmp_path/"memory.sqlite")
    def body(fit,market,day,series):
        return {"fit_id":fit,"underlying":market,"holdout_sources":[{
            "session_date":day,"normalized_training_sha256":series,
            "futures_sha256":"a"*64,"options_source_manifest_sha256":"b"*64}]}
    original = body("1"*64,"NIFTY","2026-11-04","c"*64)
    assert calibration._commit_evaluation(store,original,"2"*64)
    changed = body("3"*64,"NIFTY","2026-11-04" if alias=="date" else "2026-11-05",
                   "d"*64 if alias=="date" else "c"*64)
    with pytest.raises(ValueError,match="Holdout consumption"):
        calibration._commit_evaluation(store,changed,"4"*64)
    assert store.get_learning("4"*64) is None
    assert len(store.list_learnings(calibration.HOLDOUT_TOPIC)) == 2
    assert calibration._commit_evaluation(store,dict(changed,underlying="BANKNIFTY"),"5"*64)


@pytest.mark.parametrize("first_phase", ["discovery", "holdout"])
def test_discovery_and_holdout_are_disjoint_across_experiments(cohorts, first_phase):
    source, plan, discovery, later, discovery_pin = cohorts
    later_pin = index(later, source, plan, (
        ("2026-11-04", "0.10", True), ("2026-11-05", "0.15", True),
    ))
    memory = source / "shared.sqlite"
    fit = calibration.run_fit(discovery, discovery_sha256=discovery_pin,
                              holdout_sha256=later_pin, underlying="NIFTY", memory=memory)
    def evaluate():
        return calibration.run_evaluate(later, holdout_sha256=later_pin, fit_id=fit["fit_id"],
                                        fit_sha256=fit["fit_sha256"], memory=memory)
    def train_on_later():
        return calibration.run_fit(later, discovery_sha256=later_pin, holdout_sha256="1"*64,
                                   underlying="NIFTY", memory=memory)
    if first_phase == "discovery":
        assert train_on_later()["added"]
        with pytest.raises(ValueError, match="Holdout consumption"):
            evaluate()
        assert not LearningStore(memory).list_learnings(calibration.RESULT_TOPIC)
    else:
        assert evaluate()["added"]
        with pytest.raises(ValueError, match="overlap"):
            train_on_later()
        assert len(LearningStore(memory).list_learnings(calibration.FIT_TOPIC)) == 1


@pytest.mark.parametrize("mixed", [True, False])
def test_declared_class_cannot_cross_frozen_training_boundary(cohorts, mixed):
    source, plan, discovery, later, discovery_pin = cohorts
    options = source / "session/options.json"
    raw = json.loads(options.read_text())
    raw["dataset_class_claim"] = "UNVERIFIED_RESEARCH_SAMPLE"
    options.write_text(json.dumps(raw))
    if not mixed:
        future = source / "session/future.json"
        raw = json.loads(future.read_text())
        raw["declaration"]["dataset_class_claim"] = "UNVERIFIED_RESEARCH_SAMPLE"
        future.write_text(json.dumps(raw))
    later_pin = index(later, source, plan, (
        ("2026-11-04", "0.10", True), ("2026-11-05", "0.15", True),
    ))
    memory = source / "class.sqlite"
    fit = calibration.run_fit(discovery, discovery_sha256=discovery_pin,
                              holdout_sha256=later_pin, underlying="NIFTY", memory=memory)
    with pytest.raises(ValueError, match="declared dataset class"):
        calibration.run_evaluate(later, holdout_sha256=later_pin, fit_id=fit["fit_id"],
                                 fit_sha256=fit["fit_sha256"], memory=memory)
    if mixed:
        with pytest.raises(ValueError, match="one declared dataset class"):
            calibration.run_fit(later, discovery_sha256=later_pin, holdout_sha256=discovery_pin,
                                underlying="NIFTY", memory=memory)
