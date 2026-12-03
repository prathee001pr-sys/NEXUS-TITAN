"""Fresh digest-pinned prepared replay plus local reference-document integrity.

No document parsing or authentication, provider access, broker execution or
promotion. Only a single flat long-option research case is supported.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from nexus_titan.data.bounded_source import read_bounded_regular_file
from nexus_titan.data.fo_manifest import read_manifest
from scripts.compare_fo_reference import compare, _pinned, _sha, _scope
from scripts.verify_prepared_fo_replay import FILES, run_prepared_replay

MAX_DOCUMENT_BYTES = 8 * 1024 * 1024


def _document_digest(path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("linked document blocked")
    data = read_bounded_regular_file(path, MAX_DOCUMENT_BYTES)
    if not data:
        raise ValueError("empty source document")
    return hashlib.sha256(data).hexdigest()


def _outside(root, path):
    path = Path(path)
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("linked input blocked")
    resolved = path.resolve(strict=True)
    if resolved.is_relative_to(root):
        raise ValueError("reference inputs must be outside prepared bundle")
    return resolved


def _report_digest(report):
    return hashlib.sha256(json.dumps(report, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def compare_prepared_reference(root, reference_path, document_path, *,
                               evidence_sha256, reference_sha256):
    """Freshly execute the existing verifier; pin the reference and document bytes."""
    root = Path(root)
    if not root.is_dir() or any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError("existing nonlinked bundle required")
    root = root.resolve(strict=True)
    reference_path = _outside(root, reference_path)
    document_path = _outside(root, document_path)
    if reference_path.samefile(document_path):
        raise ValueError("separate reference and document required")

    reference = _pinned(reference_path, reference_sha256)
    source_sha = _sha(reference["source_document_sha256"])
    if source_sha == reference_sha256 or not hmac.compare_digest(
            _document_digest(document_path), source_sha):
        raise ValueError("source document digest mismatch")

    evidence_path = root / "preparation-evidence.json"
    evidence = _pinned(evidence_path, evidence_sha256)
    generated = evidence.get("generated_sha256")
    if type(generated) is not dict or set(generated) != set(FILES):
        raise ValueError("unexpected prepared inventory")
    prepared_digests = {_sha(value) for value in generated.values()} | {evidence_sha256}
    if source_sha in prepared_digests or reference_sha256 in prepared_digests:
        raise ValueError("reference cannot reuse prepared source bytes")

    report = run_prepared_replay(root, expected_evidence_sha256=evidence_sha256)
    if (type(report) is not dict or report.get("schema") != "titan.fo.prepared-replay-verification.v1"
            or report.get("status") != "OFFLINE_RESEARCH_REPLAY_ONLY"
            or report.get("preparation_evidence_sha256") != evidence_sha256
            or type(report.get("verified_input_count")) is not int
            or report["verified_input_count"] != len(FILES)
            or "derived_research_cash" in report
            or any(report.get(k) is not False for k in (
                "official_contract_metadata_verified", "license_verified",
                "real_market_performance_verified", "paper_order_authorized",
                "live_trading_authorized"))
            or type(report.get("broker_orders_transmitted")) is not int
            or report["broker_orders_transmitted"] != 0):
        raise ValueError("fresh replay receipt scope mismatch")
    result = compare(report, reference, replay_sha256=_report_digest(report),
                     reference_sha256=reference_sha256)

    # Recheck original local reference inputs and evidence after the replay.
    _pinned(reference_path, reference_sha256)
    _pinned(evidence_path, evidence_sha256)
    if not hmac.compare_digest(_document_digest(document_path), source_sha):
        raise ValueError("source document changed during comparison")
    return {**result, "schema": "titan.fo.prepared-reference-comparison.v1",
            "preparation_evidence_sha256": evidence_sha256,
            "verified_input_count": len(FILES),
            "fresh_prepared_replay_completed": True,
            "source_document_bytes_match_declared_digest": True,
            "replay_digest_format": "sorted-compact-json-utf8",
            "transcription_authenticated": False,
            "document_authenticity_verified": False}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--reference", type=Path, required=True)
    p.add_argument("--document", type=Path, required=True)
    p.add_argument("--evidence-sha256", required=True)
    p.add_argument("--reference-sha256", required=True)
    a = p.parse_args(argv)
    try:
        result = compare_prepared_reference(a.root, a.reference, a.document,
                                            evidence_sha256=a.evidence_sha256,
                                            reference_sha256=a.reference_sha256)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError, RuntimeError):
        print(json.dumps({**_scope(), "schema": "titan.fo.prepared-reference-comparison.v1",
                          "status": "BLOCKED", "fresh_prepared_replay_completed": False,
                          "source_document_bytes_match_declared_digest": False,
                          "transcription_authenticated": False,
                          "document_authenticity_verified": False}, sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0 if result["status"] == "ARITHMETIC_MATCH_ONLY" else 3


if __name__ == "__main__":
    raise SystemExit(main())
