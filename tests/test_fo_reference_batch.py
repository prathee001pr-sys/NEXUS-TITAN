"""Multi-session reference batch, using fabricated source and document bytes."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from scripts import compare_fo_reference_batch as runner
from scripts.build_fo_runner import build
from scripts.verify_prepared_fo_replay import run_prepared_replay
from nexus_titan.data.fo_prepare_intake import prepare_fo_intake, write_prepared_bundle

ROOT = Path(__file__).resolve().parents[1]
inputs = runpy.run_path(str(ROOT / "tests/test_fo_prepare_intake.py"))["inputs"]


def put(path, obj):
    data = json.dumps(obj, sort_keys=True).encode()
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def case(root, name, market, day, fee_delta=0):
    from datetime import date
    a = inputs()
    a["underlying"], a["session_date"] = market, date.fromisoformat(day)
    for k in ("futures", "options", "master"):
        a[k] = a[k].replace(b"NIFTY", market.encode()).replace(b"2026-11-02", day.encode())
    for k in ("entry_at", "exit_at"):
        a["plan"][k] = a["plan"][k].replace("2026-11-02", day)
    a["options"] = a["options"].replace(b",100,200\n", b",500,500\n")
    folder = root / name
    folder.mkdir()
    bundle = folder / "bundle"
    ev = write_prepared_bundle(bundle, prepare_fo_intake(**a))
    q = run_prepared_replay(bundle, expected_evidence_sha256=ev)["quote_replay"]
    doc = ("Fabricated test-only reference " + name).encode()
    (folder / "original.bin").write_bytes(doc)
    ref = {"schema": "titan.fo.closed-reference.v1", "session_date": day,
           "source_document_sha256": hashlib.sha256(doc).hexdigest(),
           **{k:q[k] for k in ("underlying", "expiry_date", "option_type", "strike", "lot_size")}}
    for side, leg in (("buy", q["entry"]), ("sell", q["exit"])):
        ref[side] = {k:leg[k] for k in runner.METRICS}
    ref["buy"]["fees_paise"] += fee_delta
    return {"folder": name, "underlying": market, "session_date": day,
            "evidence_sha256": ev, "reference_sha256": put(folder / "reference.json", ref)}


def manifest(root, rows):
    return put(root / "reference-batch.json", {"schema": runner.SCHEMA, "cases": rows})


def test_two_market_batch_and_no_authority(tmp_path):
    rows = [case(tmp_path, "a", "NIFTY", "2026-11-02"),
            case(tmp_path, "b", "BANKNIFTY", "2026-11-03")]
    pin = manifest(tmp_path, rows)
    result = runner.compare_batch(tmp_path, manifest_sha256=pin)
    assert result["status"] == "REFERENCE_BATCH_MATCH_ONLY"
    assert result["summary"]["matched_cases"] == 2
    assert result["by_underlying"]["NIFTY"]["cases"] == 1
    assert result["by_underlying"]["BANKNIFTY"]["cases"] == 1
    assert result["document_authenticity_verified"] is False
    assert result["capital_carried_between_cases"] is False
    assert result["live_trading_authorized"] is False
    assert result["broker_orders_transmitted"] == 0
    assert result == runner.compare_batch(tmp_path, manifest_sha256=pin)


def test_offsetting_case_deltas_do_not_cancel(tmp_path):
    rows = [case(tmp_path, "a", "NIFTY", "2026-11-02", 1),
            case(tmp_path, "b", "BANKNIFTY", "2026-11-03", -1)]
    result = runner.compare_batch(tmp_path, manifest_sha256=manifest(tmp_path, rows))
    assert result["status"] == "REFERENCE_BATCH_DIFFERENCES"
    assert result["summary"]["difference_cases"] == 2
    assert result["summary"]["absolute_closed_net_pnl_difference_paise"] == 2
    assert result["summary"]["absolute_fee_difference_paise"] == 2


@pytest.mark.parametrize("mutation", ["duplicate", "unordered", "path", "identity",
                                      "reference-pin", "document", "reused-document", "manifest-pin"])
def test_invalid_batch_preflight_blocks_before_replay(tmp_path, monkeypatch, mutation):
    a = case(tmp_path, "a", "NIFTY", "2026-11-02")
    b = case(tmp_path, "b", "BANKNIFTY", "2026-11-03")
    rows = [a, b]
    if mutation == "duplicate":
        rows = [a, a]
    elif mutation == "unordered":
        rows.reverse()
    elif mutation == "path":
        b["folder"] = "../b"
    elif mutation == "identity":
        b["underlying"] = "NIFTY"
    elif mutation == "reference-pin":
        b["reference_sha256"] = "0"*64
    elif mutation == "document":
        (tmp_path / "b/original.bin").write_bytes(b"tampered")
    elif mutation == "reused-document":
        doc = (tmp_path / "a/original.bin").read_bytes()
        (tmp_path / "b/original.bin").write_bytes(doc)
        path = tmp_path / "b/reference.json"
        ref = json.loads(path.read_bytes())
        ref["source_document_sha256"] = hashlib.sha256(doc).hexdigest()
        b["reference_sha256"] = put(path, ref)
    pin = manifest(tmp_path, rows)
    if mutation == "manifest-pin":
        pin = "0"*64
    monkeypatch.setattr(runner, "compare_prepared_reference", lambda *a, **k: pytest.fail("unexpected replay"))
    with pytest.raises(ValueError):
        runner.compare_batch(tmp_path, manifest_sha256=pin)


def test_late_change_to_earlier_document_blocks(tmp_path, monkeypatch):
    rows = [case(tmp_path, "a", "NIFTY", "2026-11-02"),
            case(tmp_path, "b", "BANKNIFTY", "2026-11-03")]
    pin = manifest(tmp_path, rows)
    original = runner.compare_prepared_reference
    def change(*a, **k):
        result = original(*a, **k)
        if a[0].parent.name == "b":
            (tmp_path / "a/original.bin").write_bytes(b"changed after first case")
        return result
    monkeypatch.setattr(runner, "compare_prepared_reference", change)
    with pytest.raises(ValueError, match="document digest"):
        runner.compare_batch(tmp_path, manifest_sha256=pin)


@pytest.mark.parametrize("field,value", [("live_trading_authorized", True),
                                         ("broker_orders_transmitted", False),
                                         ("status", "REFERENCE_DIFFERENCES")])
def test_false_receipt_rejected(tmp_path, monkeypatch, field, value):
    row = case(tmp_path, "a", "NIFTY", "2026-11-02")
    pin = manifest(tmp_path, [row])
    original = runner.compare_prepared_reference
    def change(*a, **k):
        result = original(*a, **k)
        result[field] = value
        return result
    monkeypatch.setattr(runner, "compare_prepared_reference", change)
    with pytest.raises(ValueError):
        runner.compare_batch(tmp_path, manifest_sha256=pin)


def test_portable_batch_differences_and_blocked(tmp_path):
    row = case(tmp_path, "a", "NIFTY", "2026-11-02", 1)
    pin = manifest(tmp_path, [row])
    app = tmp_path / "runner.pyz"
    build(app)
    cmd = [sys.executable, "-I", "-S", str(app), "compare-reference-batch",
           "--root", str(tmp_path), "--manifest-sha256", pin]
    def invoke(code):
        r = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True, timeout=30)
        assert r.returncode == code, (r.stdout, r.stderr)
        assert str(tmp_path) not in r.stdout
        return json.loads(r.stdout)
    assert invoke(3)["summary"]["difference_cases"] == 1
    (tmp_path / "a/bundle/depth.json").write_bytes(b"bad")
    assert invoke(2)["verified_cases"] == 0
