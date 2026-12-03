"""Bounded, private multi-session F&O reference comparisons; no trading authority."""
from __future__ import annotations

import argparse
import hmac
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from nexus_titan.data.fo_manifest import iso_date, require_fields
from scripts.compare_fo_reference import _pinned, _sha, _scope, METRICS
from scripts.compare_prepared_fo_reference import compare_prepared_reference, _document_digest

MAX_CASES = 12
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
MARKETS = ("NIFTY", "BANKNIFTY")
FIELDS = ("folder", "session_date", "underlying", "evidence_sha256", "reference_sha256")
SCHEMA = "titan.fo.reference-batch.v1"
REPORT = "titan.fo.reference-batch-report.v1"


def _directory(path):
    path = Path(path)
    if not path.is_dir() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("existing nonlinked private directory required")
    return path.resolve(strict=True)


def _preflight(root, digest):
    manifest = _pinned(root / "reference-batch.json", digest)
    require_fields(manifest, ("schema", "cases"))
    cases = manifest["cases"]
    if manifest["schema"] != SCHEMA or type(cases) is not list or not 1 <= len(cases) <= MAX_CASES:
        raise ValueError("bounded reference batch required")
    names, pins = set(), {digest}
    previous = None
    plan = []
    for case in cases:
        require_fields(case, FIELDS)
        name, market = case["folder"], case["underlying"]
        day = iso_date(case["session_date"])
        key = (day, market) if market in MARKETS else None
        if (type(name) is not str or NAME.fullmatch(name) is None or name.casefold() in names
                or key is None or (previous is not None and key <= previous)):
            raise ValueError("duplicate or unordered case identity")
        names.add(name.casefold())
        previous = key
        folder = _directory(root / name)
        bundle = _directory(folder / "bundle")
        if folder.parent != root or bundle.parent != folder:
            raise ValueError("invalid private directory layout")
        ev, ref = _sha(case["evidence_sha256"]), _sha(case["reference_sha256"])
        evidence = _pinned(bundle / "preparation-evidence.json", ev)
        reference = _pinned(folder / "reference.json", ref)
        audit = evidence.get("source_audit")
        if (type(audit) is not dict or audit.get("session_date") != day.isoformat()
                or audit.get("underlying") != market or reference.get("session_date") != day.isoformat()
                or reference.get("underlying") != market):
            raise ValueError("case identity mismatch")
        source = _sha(reference["source_document_sha256"])
        if len({ev, ref, source}) != 3 or pins.intersection((ev, ref, source)):
            raise ValueError("reused evidence, reference or document digest")
        pins.update((ev, ref, source))
        if not hmac.compare_digest(_document_digest(folder / "original.bin"), source):
            raise ValueError("document digest mismatch")
        plan.append((day.isoformat(), market, folder, bundle, ev, ref, source))
    return plan


def _summary(rows):
    return {"cases": len(rows),
            "matched_cases": sum(r["status"] == "ARITHMETIC_MATCH_ONLY" for r in rows),
            "difference_cases": sum(r["status"] == "REFERENCE_DIFFERENCES" for r in rows),
            "absolute_closed_net_pnl_difference_paise": sum(
                abs(r["differences_reference_minus_model"]["closed_net_pnl_paise"]) for r in rows),
            "absolute_fee_difference_paise": sum(
                abs(r["differences_reference_minus_model"][side]["fees_paise"])
                for r in rows for side in ("buy", "sell")),
            "absolute_notional_difference_paise": sum(
                abs(r["differences_reference_minus_model"][side]["notional_paise"])
                for r in rows for side in ("buy", "sell")),
            "absolute_filled_unit_difference": sum(
                abs(r["differences_reference_minus_model"][side]["filled_units"])
                for r in rows for side in ("buy", "sell"))}


def _checked_result(result, ev, ref, source):
    if (type(result) is not dict or result.get("schema") != "titan.fo.prepared-reference-comparison.v1"
            or result.get("preparation_evidence_sha256") != ev
            or result.get("reference_sha256") != ref or result.get("source_document_sha256") != source
            or result.get("fresh_prepared_replay_completed") is not True
            or result.get("source_document_bytes_match_declared_digest") is not True
            or type(result.get("verified_input_count")) is not int or result["verified_input_count"] != 8
            or any(type(result.get(k)) is not type(v) or result[k] != v
                   for k, v in _scope().items() if k != "schema")
            or result.get("document_authenticity_verified") is not False
            or result.get("transcription_authenticated") is not False):
        raise ValueError("invalid comparison receipt")
    _sha(result["replay_sha256"])
    delta = result["differences_reference_minus_model"]
    require_fields(delta, ("buy", "sell", "closed_net_pnl_paise"))
    for side in ("buy", "sell"):
        require_fields(delta[side], METRICS)
        if any(type(v) is not int or abs(v) > 10**15 for v in delta[side].values()):
            raise ValueError("invalid leg deltas")
    buy, sell = delta["buy"], delta["sell"]
    net = sell["notional_paise"] - sell["fees_paise"] - buy["notional_paise"] - buy["fees_paise"]
    if (type(delta["closed_net_pnl_paise"]) is not int or delta["closed_net_pnl_paise"] != net
            or buy["filled_units"] != sell["filled_units"]):
        raise ValueError("inconsistent reference deltas")
    match = all(v == 0 for side in (buy, sell) for v in side.values())
    if result.get("status") != ("ARITHMETIC_MATCH_ONLY" if match else "REFERENCE_DIFFERENCES"):
        raise ValueError("inconsistent reference status")
    return delta


def compare_batch(root, *, manifest_sha256):
    root = _directory(root)
    plan = _preflight(root, manifest_sha256)
    rows = []
    for day, market, folder, bundle, ev, ref, source in plan:
        result = compare_prepared_reference(bundle, folder / "reference.json", folder / "original.bin",
                                            evidence_sha256=ev, reference_sha256=ref)
        delta = _checked_result(result, ev, ref, source)
        rows.append({"session_date": day, "underlying": market, "status": result["status"],
                     "preparation_evidence_sha256": ev, "reference_sha256": ref,
                     "source_document_sha256": source, "replay_sha256": result["replay_sha256"],
                     "differences_reference_minus_model": delta})
    # Re-read every pin and document, including earlier cases, after the last replay.
    if _preflight(root, manifest_sha256) != plan:
        raise ValueError("batch changed during comparison")
    summary = _summary(rows)
    return {**_scope(), "schema": REPORT,
            "status": "REFERENCE_BATCH_DIFFERENCES" if summary["difference_cases"] else "REFERENCE_BATCH_MATCH_ONLY",
            "manifest_sha256": manifest_sha256, "cases": rows, "summary": summary,
            "by_underlying": {m: _summary([r for r in rows if r["underlying"] == m]) for m in MARKETS},
            "all_reference_document_bytes_checked": True,
            "document_authenticity_verified": False, "transcription_authenticated": False,
            "capital_carried_between_cases": False, "portfolio_performance_verified": False}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--manifest-sha256", required=True)
    a = p.parse_args(argv)
    try:
        result = compare_batch(a.root, manifest_sha256=a.manifest_sha256)
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, RecursionError, RuntimeError):
        print(json.dumps({**_scope(), "schema": REPORT, "status": "BLOCKED", "verified_cases": 0,
                          "all_reference_document_bytes_checked": False,
                          "document_authenticity_verified": False, "transcription_authenticated": False},
                         sort_keys=True))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0 if result["status"] == "REFERENCE_BATCH_MATCH_ONLY" else 3


if __name__ == "__main__":
    raise SystemExit(main())
