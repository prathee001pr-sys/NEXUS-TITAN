"""Bounded synthetic-only EVOLVE cycle for a private research timer.

Run one step per invocation. All records remain diagnostic; no skill or
strategy promotion, broker API, paper execution or runtime weight changes.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from nexus_titan.self_improvement.engine import LearningStore
from nexus_titan.self_improvement.research_campaign import campaign_data_sha256, _digest, run_research_campaign
from nexus_titan.self_improvement.frozen_holdout import freeze_holdout_candidate, evaluate_frozen_holdout, _fingerprint
from nexus_titan.self_improvement.parameter_evolution import AXES
from scripts.run_agent_evaluation_v2 import run as agent_review, _publish

SCHEMA = "titan.evolve.synthetic-cycle.v1"
GUARDS = dict(synthetic=True, real_market_data_verified=False, independent_market_validation=False,
              paper_order_authorized=False, live_trading_authorized=False,
              strategy_promotion_authorized=False, weight_change_authorized=False,
              broker_orders_transmitted=0)
FAMILIES = tuple(AXES)
MAX_TRIALS = 2


def fixture(window):
    """Fixed independent RNG seeds and dates; never use a market dataset."""
    if window not in (0, 1):
        raise ValueError("Unknown window")
    rng = random.Random(91523 + window)
    start = datetime(2025, 6, 2, 3, 45, tzinfo=timezone.utc) + timedelta(days=21*window)
    rows = []
    price = 150.
    for i in range(900):
        previous = price
        price = max(20., price + (0.8 if (i//23)%2 == 0 else -0.65) + rng.uniform(-1., 1.))
        stamp = start + timedelta(days=i//300, minutes=i%300)
        rows.append(dict(timestamp=stamp.isoformat(), open=previous, high=max(price,previous)+.2,
                         low=min(price,previous)-.2, close=price, volume=100000.))
    return rows


def revision():
    # Pin orchestration and existing evaluator, including agent review source.
    paths = [Path(__file__), ROOT/"scripts/run_agent_evaluation_v2.py",
             ROOT/"src/nexus_titan/self_improvement/engine.py"]
    return _digest([SCHEMA, _fingerprint(), *[hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]])


def regular(path):
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1
         or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077)):
        raise ValueError("Unsafe state file")


@contextmanager
def private_state(state):
    state = state.absolute()
    state.mkdir(mode=0o700, exist_ok=True)
    if state.is_symlink() or state.stat().st_mode & 0o077 or state.stat().st_uid != os.getuid():
        raise ValueError("Expected owner-only state directory")
    fd = os.open(state, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield state
    finally:
        os.close(fd)


def receipt(path, version):
    regular(path)
    if path.stat().st_size > 8*1024*1024:
        raise ValueError("Oversized receipt")
    wrapper = json.loads(path.read_text())
    body = wrapper["body"]
    if (set(wrapper) != {"body", "sha256"} or _digest(body) != wrapper["sha256"]
            or body.get("revision") != version or body.get("schema") != SCHEMA
            or any(type(body.get(k)) is not type(v) or body[k] != v for k,v in GUARDS.items())):
        raise ValueError("Receipt integrity mismatch")
    return body


def save(path, body):
    regular(path)
    _publish({"body":body, "sha256":_digest(body)}, path)


def retain(folder, body):
    pin = _digest(body)
    path = folder / (pin + ".json")
    if path.exists():
        if receipt(path, body["revision"]) != body:
            raise ValueError("Retained receipt mismatch")
    else:
        save(path, body)
    save(folder/"progress.json", body)


def step(state):
    """Advance one family by at most two mutations, or one agent checkpoint."""
    os.umask(0o077)
    with private_state(state) as root:
        ver = revision()
        folder = root/ver
        with private_state(folder):
            db = folder/"learning.sqlite"
            for suffix in ("", "-wal", "-shm", "-journal"):
                regular(Path(str(db)+suffix))
            store = LearningStore(db)
            status_path = folder/"progress.json"
            current = receipt(status_path, ver) if status_path.exists() else dict(
                schema=SCHEMA, revision=ver, families={}, agent=None, discovery=None, **GUARDS)
            if not set(current["families"]) <= set(FAMILIES):
                raise ValueError("Invalid family list")
            if current["agent"] is not None:
                agent_path = folder/"agent-report.json"
                regular(agent_path)
                if agent_path.stat().st_size > 16*1024*1024:
                    raise ValueError("Agent report size")
                report = json.loads(agent_path.read_text())
                if _digest(report) != current["agent"]["report_sha256"]:
                    raise ValueError("Agent report integrity mismatch")
                if store.get_learning(current["agent"]["checkpoint"]["learning_id"]) is None:
                    raise ValueError("Missing agent learning checkpoint")
            if current["agent"] is None:
                report = agent_review()
                checked = store.checkpoint_agent_evaluation(report)
                agent_path = folder/"agent-report.json"
                regular(agent_path)
                _publish(report,agent_path)
                # Existing LearningStore retains diagnoses, including rejected trials.
                current["agent"] = dict(report_sha256=_digest(report), checkpoint=checked,
                    risk_cases=len(report["risk"]), consensus_cases=len(report["consensus"]))
            elif (current.get("discovery") or {}).get("status") != "COMPLETE":
                discovery = fixture(0)
                report = run_research_campaign(store, discovery,
                    data_sha256=campaign_data_sha256(discovery), contract_id="SYNTHETIC.FO.CE",
                    instrument_type="OPTIONS", baseline_key="sma", instrument_lot_size=10,
                    starting_capital=3000000., stop_loss_pct=5., slippage_per_side=.05,
                    max_new_trials=MAX_TRIALS)
                current["discovery"] = {k:report[k] for k in (
                    "campaign_id","status","remaining_candidates","research_shortlist")}
            else:
                family = next((k for k in FAMILIES if current["families"].get(k,{}).get("status")
                               not in ("NO_ELIGIBLE_CANDIDATE","HOLDOUT_EVALUATED")), None)
                if family is None:
                    return current
                discovery, later = fixture(0), fixture(1)
                settings = dict(data_sha256=campaign_data_sha256(discovery), contract_id="SYNTHETIC.FO.CE",
                    instrument_type="OPTIONS", family=family, instrument_lot_size=10,
                    starting_capital=3000000., stop_loss_pct=5., slippage_per_side=.05,
                    max_new_trials=MAX_TRIALS)
                frozen = freeze_holdout_candidate(store, discovery, campaign_settings=settings,
                         holdout_data_sha256=campaign_data_sha256(later))
                row = dict(status=frozen["status"], campaign_id=frozen["campaign_id"] if "campaign_id" in frozen
                           else frozen["plan"]["campaign_id"])
                if frozen["status"] == "FROZEN":
                    result = evaluate_frozen_holdout(store, later, plan_id=frozen["plan_id"],
                                                     plan_sha256=frozen["plan_sha256"])
                    row.update(status="HOLDOUT_EVALUATED", plan_id=frozen["plan_id"],
                               plan_sha256=frozen["plan_sha256"], result_id=result["result_id"],
                               result_sha256=result["result_sha256"], disposition=result["disposition"])
                current["families"][family] = row
            current["complete"] = len(current["families"]) == len(FAMILIES) and all(
                row["status"] in ("NO_ELIGIBLE_CANDIDATE","HOLDOUT_EVALUATED") for row in current["families"].values())
            retain(folder,current)
            return current


def read_revision(state, version, expected_sha256):
    """Review any preserved revision by its external receipt pin.

    This allows reverting the REVIEW view to older evidence, never activating
    a strategy or reverting live configuration.
    """
    if any(len(v)!=64 or any(c not in "0123456789abcdef" for c in v) for v in (version,expected_sha256)):
        raise ValueError("Invalid revision")
    with private_state(state) as root:
        folder=root/version
        if not folder.is_dir() or folder.is_symlink():
            raise ValueError("Unknown revision")
        body=receipt(folder/(expected_sha256+".json"),version)
        if _digest(body)!=expected_sha256:
            raise ValueError("Review selection pin mismatch")
        return body


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state",type=Path,required=True)
    parser.add_argument("--review-revision")
    parser.add_argument("--receipt-sha256")
    args=parser.parse_args()
    if bool(args.review_revision)!=bool(args.receipt_sha256):
        parser.error("Review revision and receipt pin must be supplied together")
    body=read_revision(args.state,args.review_revision,args.receipt_sha256) if args.review_revision else step(args.state)
    print(json.dumps({"body":body,"sha256":_digest(body)},allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
