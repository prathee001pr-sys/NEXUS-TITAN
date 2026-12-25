"""Synthetic end-to-end fresh replay comparison; no actual broker documents."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from scripts import compare_prepared_fo_reference as runner
from scripts.build_fo_runner import build
from scripts.verify_prepared_fo_replay import run_prepared_replay
from nexus_titan.data.fo_prepare_intake import prepare_fo_intake, write_prepared_bundle

ROOT = Path(__file__).resolve().parents[1]
inputs = runpy.run_path(str(ROOT / "tests/test_fo_prepare_intake.py"))["inputs"]


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def setup(tmp, market="NIFTY", kind="CE", *, depth=500):
    a = inputs()
    a["underlying"] = market
    for key in ("master", "options"):
        a[key] = a[key].replace(b"NIFTY", market.encode())
    a["options"] = a["options"].replace(b",100,200\n", f",{depth},{depth}\n".encode())
    if kind == "PE":
        a["plan"]["option_symbol"] = "PUT"
    root = tmp / "bundle"
    evidence = write_prepared_bundle(root, prepare_fo_intake(**a))
    document = tmp / "fabricated-reference.txt"
    document.write_bytes(b"Fabricated independent reference fixture; not a broker document")
    report = run_prepared_replay(root, expected_evidence_sha256=evidence)
    q = report["quote_replay"]
    # Test-only transcription from fabricated report. Never evidence of independence.
    r = {"schema": "titan.fo.closed-reference.v1", "session_date": "2026-11-02",
         "source_document_sha256": sha(document),
         **{k: q[k] for k in ("underlying", "expiry_date", "option_type", "strike", "lot_size")}}
    for side, leg in (("buy", q["entry"]), ("sell", q["exit"] or q["entry"])):
        r[side] = {k: leg[k] for k in ("filled_units", "notional_paise", "fees_paise")}
    reference = tmp / "reference.json"
    reference.write_text(json.dumps(r), encoding="utf-8")
    return root, reference, document, dict(evidence_sha256=evidence, reference_sha256=sha(reference))


def update(path, key, value, pins):
    r = json.loads(path.read_bytes())
    r[key] = value
    path.write_text(json.dumps(r), encoding="utf-8")
    pins["reference_sha256"] = sha(path)


@pytest.mark.parametrize("market,kind", [("NIFTY","CE"), ("NIFTY","PE"),
                                        ("BANKNIFTY","CE"), ("BANKNIFTY","PE")])
def test_fresh_prepared_case_and_source_integrity(tmp_path, market, kind):
    root, reference, document, pins = setup(tmp_path, market, kind)
    before = {p: sha(p) for p in tmp_path.rglob("*") if p.is_file()}
    result = runner.compare_prepared_reference(root, reference, document, **pins)
    assert result["status"] == "ARITHMETIC_MATCH_ONLY"
    assert result["fresh_prepared_replay_completed"] is True
    assert result["source_document_bytes_match_declared_digest"] is True
    assert result["verified_input_count"] == 8
    assert result["preparation_evidence_sha256"] == pins["evidence_sha256"]
    assert result == runner.compare_prepared_reference(root, reference, document, **pins)
    assert before == {p: sha(p) for p in tmp_path.rglob("*") if p.is_file()}
    for field in ("source_authenticated", "document_authenticity_verified",
                  "transcription_authenticated", "actual_fills_verified", "broker_costs_reconciled",
                  "live_trading_authorized", "production_ready", "paper_order_authorized"):
        assert result[field] is False
    assert result["broker_orders_transmitted"] == 0


@pytest.mark.parametrize("mutation", ["document", "reference", "evidence-pin", "empty-document",
                                      "same-file", "inside-bundle", "copied-prepared-input"])
def test_invalid_reference_inputs_block_before_replay(tmp_path, monkeypatch, mutation):
    root, reference, document, pins = setup(tmp_path)
    if mutation == "document":
        document.write_bytes(b"changed")
    elif mutation == "reference":
        reference.write_bytes(reference.read_bytes() + b" ")
    elif mutation == "evidence-pin":
        pins["evidence_sha256"] = "0"*64
    elif mutation == "empty-document":
        document.write_bytes(b"")
        update(reference, "source_document_sha256", sha(document), pins)
    elif mutation == "same-file":
        document = reference
    elif mutation == "inside-bundle":
        document = root / "depth.json"
        update(reference, "source_document_sha256", sha(document), pins)
    else:
        document.write_bytes((root / "depth.json").read_bytes())
        update(reference, "source_document_sha256", sha(document), pins)
    monkeypatch.setattr(runner, "run_prepared_replay", lambda *a, **k: pytest.fail("unexpected replay"))
    with pytest.raises((ValueError, OSError)):
        runner.compare_prepared_reference(root, reference, document, **pins)


@pytest.mark.parametrize("name", ["depth.json", "replay.json", "future/future.csv",
                                  "options/chain_0.csv", "preparation-evidence.json"])
def test_tampered_prepared_bundle_blocks(tmp_path, name):
    root, reference, document, pins = setup(tmp_path)
    p = root / name
    p.write_bytes(p.read_bytes()+b" ")
    with pytest.raises(ValueError, match="digest mismatch"):
        runner.compare_prepared_reference(root, reference, document, **pins)


@pytest.mark.parametrize("field,value", [("license_verified", True), ("verified_input_count", True),
                                         ("broker_orders_transmitted", False), ("live_trading_authorized", True)])
def test_unsafe_fresh_receipt_rejected(tmp_path, monkeypatch, field, value):
    root, reference, document, pins = setup(tmp_path)
    report = run_prepared_replay(root, expected_evidence_sha256=pins["evidence_sha256"])
    report[field] = value
    monkeypatch.setattr(runner, "run_prepared_replay", lambda *a, **k: report)
    with pytest.raises(ValueError, match="scope mismatch"):
        runner.compare_prepared_reference(root, reference, document, **pins)


@pytest.mark.parametrize("which", ["document", "reference", "evidence"])
def test_mutation_during_replay_blocks(tmp_path, monkeypatch, which):
    root, reference, document, pins = setup(tmp_path)
    original = runner.run_prepared_replay
    def mutate(*a, **k):
        result = original(*a, **k)
        path = {"document": document, "reference": reference,
                "evidence": root / "preparation-evidence.json"}[which]
        path.write_bytes(path.read_bytes()+b" ")
        return result
    monkeypatch.setattr(runner, "run_prepared_replay", mutate)
    with pytest.raises(ValueError):
        runner.compare_prepared_reference(root, reference, document, **pins)


def test_portable_match_difference_and_tamper(tmp_path):
    root, reference, document, pins = setup(tmp_path)
    app = tmp_path / "runner.pyz"
    build(app)
    def invoke(code):
        result = subprocess.run([sys.executable, "-I", "-S", str(app), "compare-prepared-reference",
            "--root", str(root), "--reference", str(reference), "--document", str(document),
            "--evidence-sha256", pins["evidence_sha256"], "--reference-sha256", pins["reference_sha256"]],
            cwd=tmp_path, capture_output=True, text=True, timeout=30)
        assert result.returncode == code, (result.stdout, result.stderr)
        assert str(tmp_path) not in result.stdout
        return json.loads(result.stdout)
    assert invoke(0)["status"] == "ARITHMETIC_MATCH_ONLY"
    buy = json.loads(reference.read_bytes())["buy"]
    buy["fees_paise"] += 1
    update(reference, "buy", buy, pins)
    assert invoke(3)["differences_reference_minus_model"]["closed_net_pnl_paise"] == -1
    document.write_bytes(b"changed")
    assert invoke(2)["status"] == "BLOCKED"


def test_nonclosed_case_not_accepted(tmp_path):
    root, reference, document, pins = setup(tmp_path, depth=0)
    with pytest.raises(ValueError):
        runner.compare_prepared_reference(root, reference, document, **pins)


def test_linked_document_blocked(tmp_path):
    root, reference, document, pins = setup(tmp_path)
    link = tmp_path / "linked-document"
    try:
        link.symlink_to(document)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        runner.compare_prepared_reference(root, reference, link, **pins)
