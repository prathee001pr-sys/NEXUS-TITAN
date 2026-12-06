"""Replay a pinned prepared F&O bundle in an isolated temporary directory.

Local offline research only. A digest pins bytes, not their provenance.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"src"))
from nexus_titan.data.bounded_source import read_bounded_regular_file
from nexus_titan.data.fo_manifest import read_manifest
from nexus_titan.data.fo_prepare_intake import DECLARED_SOURCE_CLASSES
from scripts.run_fo_local_intake import run_local_intake

FILES={
    "future/future.csv":2_000_000,
    "options/chain_0.csv":8*1024*1024,
    "options/chain_1.csv":8*1024*1024,
    "future.json":128*1024,
    "options.json":128*1024,
    "depth.json":128*1024,
    "replay.json":128*1024,
    "intake.json":128*1024,
}
SHA=re.compile(r"[0-9a-f]{64}")
UNCLASSIFIED = "UNCLASSIFIED_LOCAL_REPLAY"


def _digest(value):
    return type(value) is str and SHA.fullmatch(value) is not None


def _safe(root,name):
    path=root/name
    if any(p.is_symlink() for p in (path,*path.parents)):
        raise ValueError("Linked path blocked")
    return path


def preparation_source_class(evidence):
    source_class = evidence.get("source_class", UNCLASSIFIED)
    if (source_class not in (*DECLARED_SOURCE_CLASSES, UNCLASSIFIED)
            or evidence.get("source_class_authenticated", False) is not False):
        raise ValueError("Invalid replay preparation source class")
    return source_class


def run_prepared_replay(root,*,expected_evidence_sha256,research_cash_paise=None):
    """Pin the evidence and all eight inputs; execute only the private copy.

    Expected evidence digest must come from a separately retained preparation
    record. Local matching hashes do not authenticate exchange or vendor.
    """
    if research_cash_paise is not None and (type(research_cash_paise) is not int
            or not 1<=research_cash_paise<=10**15):
        raise ValueError("Bounded research cash override required")
    if not _digest(expected_evidence_sha256):
        raise ValueError("Explicit evidence SHA-256 required")
    root=Path(root)
    if not root.is_dir() or any(p.is_symlink() for p in (root,*root.parents)):
        raise ValueError("Existing nonlinked input root required")
    root=root.resolve(strict=True)
    evidence,digest=read_manifest(_safe(root,"preparation-evidence.json"))
    if not hmac.compare_digest(digest,expected_evidence_sha256):
        raise ValueError("Preparation evidence digest mismatch")
    if (evidence.get("schema")!="titan.fo.preparation-evidence.v1"
            or evidence.get("status")!="PREPARED_UNVERIFIED_RESEARCH_ONLY"
            or any(evidence.get(k) is not False for k in
                ("depth_independently_authenticated","official_contract_metadata_verified",
                 "license_verified","real_replay_verified","paper_order_authorized",
                 "live_trading_authorized"))
            or type(evidence.get("broker_orders_transmitted")) is not int
            or evidence["broker_orders_transmitted"]!=0):
        raise ValueError("Preparation evidence scope mismatch")
    source_class = preparation_source_class(evidence)
    hashes=evidence.get("generated_sha256")
    if type(hashes) is not dict or set(hashes)!=set(FILES) or not all(_digest(v) for v in hashes.values()):
        raise ValueError("Unexpected generated file inventory")
    with tempfile.TemporaryDirectory(prefix="titan-offline-replay-") as tmp:
        isolated=Path(tmp)
        for name,budget in FILES.items():
            payload=read_bounded_regular_file(_safe(root,name),budget)
            if not hmac.compare_digest(hashlib.sha256(payload).hexdigest(),hashes[name]):
                raise ValueError("Prepared input digest mismatch")
            target=isolated/name
            target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            with target.open("xb") as f:
                f.write(payload)
        derived=None
        if research_cash_paise is not None:
            # Original pinned bytes verified above; derive only a local research
            # cash input. Never replace the source plan or its evidence digest.
            plan,original_sha=read_manifest(isolated/"replay.json")
            original=plan.get("starting_cash_paise")
            if type(original) is not int or not 1<=original<=10**15:
                raise ValueError("Invalid original research cash")
            plan["starting_cash_paise"]=research_cash_paise
            payload=(json.dumps(plan,sort_keys=True,indent=2,allow_nan=False)+"\n").encode()
            (isolated/"replay.json").write_bytes(payload)
            derived={"original_plan_sha256":original_sha,
                     "derived_plan_sha256":hashlib.sha256(payload).hexdigest(),
                     "original_starting_cash_paise":original,
                     "derived_starting_cash_paise":research_cash_paise}
        report=run_local_intake(isolated,quote_replay="replay.json")
        replay=report.get("quote_replay")
        if (report.get("status")!="STRUCTURAL_QA_PASSED_ONLY" or type(replay) is not dict
                or replay.get("status") not in ("POSITION_CLOSED","OPEN_POSITION","NO_ENTRY_FILL")
                or any(replay.get(k) is not False for k in
                    ("market_depth_authenticated","broker_costs_reconciled","actual_fills_verified",
                     "strategy_performance_verified","paper_order_authorized","live_trading_authorized"))
                or type(replay.get("broker_orders_transmitted")) is not int
                or replay["broker_orders_transmitted"]!=0):
            raise ValueError("Replay scope mismatch")
        if derived is not None and (replay.get("plan_sha256")!=derived["derived_plan_sha256"]
                or replay.get("starting_cash_paise")!=research_cash_paise):
            raise ValueError("Derived research plan mismatch")
        return {
            **({"derived_research_cash":derived} if derived is not None else {}),
            "schema":"titan.fo.prepared-replay-verification.v1",
            "status":"OFFLINE_RESEARCH_REPLAY_ONLY",
            "preparation_evidence_sha256":digest,
            "source_class": source_class,
            "source_class_authenticated": False,
            "verified_input_count":len(FILES),
            "quote_replay":replay,
            "official_contract_metadata_verified":False,
            "license_verified":False,
            "real_market_performance_verified":False,
            "paper_order_authorized":False,
            "live_trading_authorized":False,
            "broker_orders_transmitted":0,
        }


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--evidence-sha256",required=True)
    a=p.parse_args(argv)
    try:
        result=run_prepared_replay(a.root,expected_evidence_sha256=a.evidence_sha256)
        print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
        return 0
    except (OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False,
                          "broker_orders_transmitted":0}))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
