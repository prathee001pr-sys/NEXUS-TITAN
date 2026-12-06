"""Fit and replay frozen per-market directional calibration from pinned coverage indexes."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.inspect_fo_cross_batch_coverage import run as inspect_coverage
from scripts.inspect_fo_historical_coverage import _hash
from scripts.run_fo_session_calibration import (
    MIN_CALLS, MIN_DATES, _diagnostics, _digest, _evaluator_sha256, _json, _score,
)
from nexus_titan.research.stage60_purged_oos import summarize_regime_counts
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore

SCHEMA = "titan.fo.cross-batch-calibration.v1"
FIT_TOPIC = "fo-cross-batch-calibration-fit"
RESULT_TOPIC = "fo-cross-batch-calibration-result"
MARKETS = ("NIFTY", "BANKNIFTY")


def _evaluator():
    pins = [_evaluator_sha256()]
    for name in ("scripts.inspect_fo_cross_batch_coverage", "scripts.run_fo_cross_batch_calibration"):
        spec = find_spec(name)
        source = spec.loader.get_source(name) if spec and spec.loader else None
        if source is None:
            raise ValueError("Cross-batch evaluator source unavailable")
        pins.append(_digest(source))
    return _digest(pins)


def _market_cases(root, pin, market):
    if market not in MARKETS:
        raise ValueError("One requested F&O underlying required")
    report = inspect_coverage(root, expected_sha256=pin, include_training_cases=True)
    if report["status"] != "DECLARED_COVERAGE_STRUCTURAL_ONLY":
        raise ValueError("Training requires complete declared coverage")
    cases = [row for row in report["training_cases"] if row["underlying"] == market]
    if len(cases) < MIN_DATES:
        raise ValueError("At least two inspected sessions in the selected market required")
    return cases


def _sources(cases):
    return [{key: row[key] for key in ("session_date", "normalized_training_sha256",
            "futures_sha256", "options_source_manifest_sha256")} for row in cases]


def _counts(case):
    return case["directional_oos"]["origin_regimes"]["by_regime"]


def _fit_id(market, sources, evaluator):
    # Source encoding and index layout cannot register another fit of the same series.
    return _digest([SCHEMA, "fit", market, sorted(row["normalized_training_sha256"] for row in sources), evaluator])


def _save(store, identity, topic, body):
    return bool(store.add_learnings_once([LearningRecord(
        identity, topic, _json(body), _digest(body), datetime.now(timezone.utc).isoformat(),
        0.0, "Local directional calibration and negative evidence, research only.", ("research-only", topic),
    )]))


def run_fit(root, *, discovery_sha256, holdout_sha256, underlying, memory):
    discovery_pin, holdout_pin = _hash(discovery_sha256), _hash(holdout_sha256)
    if discovery_pin == holdout_pin:
        raise ValueError("Discovery and holdout coverage must differ")
    cases = _market_cases(root, discovery_pin, underlying)
    counts = summarize_regime_counts([_counts(case) for case in cases])
    days = Counter(regime for case in cases for regime, row in _counts(case).items()
                   if row["directional_predictions"])
    rates = {
        regime: [row["correct_directions"] + 1, row["directional_predictions"] + 2]
        for regime, row in counts.items()
        if row["directional_predictions"] >= MIN_CALLS and days[regime] >= MIN_DATES
    }
    total = sum(counts[key]["directional_predictions"] for key in rates)
    correct = sum(counts[key]["correct_directions"] for key in rates)
    sources = _sources(cases)
    evaluator = _evaluator()
    fit_id = _fit_id(underlying, sources, evaluator)
    plan = {"schema": SCHEMA, "fit_id": fit_id, "underlying": underlying,
            "target": "STAGE60_DIRECTIONAL_CALL_CORRECT",
            "discovery_index_sha256": discovery_pin, "holdout_index_sha256": holdout_pin,
            "evaluator_sha256": evaluator, "discovery_sources": sources,
            "fit_calls": total, "fit_sessions": len(cases), "regime_rates": rates,
            "pooled_rate": [correct + 1, total + 2] if total else None,
            "regime_support_sessions": dict(sorted(days.items())),
            "strategy_promotion_authorized": False, "paper_order_authorized": False,
            "live_trading_authorized": False, "broker_orders_transmitted": 0}
    added = _save(LearningStore(memory), fit_id, FIT_TOPIC, plan)
    return {"status": "FROZEN_CROSS_BATCH_CALIBRATION", "fit_id": fit_id,
            "fit_sha256": _digest(plan), "plan": plan, "added": added}


def run_evaluate(root, *, holdout_sha256, fit_id, fit_sha256, memory):
    holdout_pin = _hash(holdout_sha256)
    store = LearningStore(memory)
    record = store.get_learning(_hash(fit_id))
    if (record is None or record.topic != FIT_TOPIC or record.source != _hash(fit_sha256)
            or record.confidence != 0.0 or record.tags != ("research-only", FIT_TOPIC)):
        raise ValueError("Frozen cross-batch fit missing or pin mismatch")
    plan = json.loads(record.content)
    if (plan["schema"] != SCHEMA or _digest(plan) != fit_sha256
            or plan["fit_id"] != fit_id
            or plan["evaluator_sha256"] != _evaluator()
            or fit_id != _fit_id(plan["underlying"], plan["discovery_sources"], plan["evaluator_sha256"])
            or plan["holdout_index_sha256"] != holdout_pin):
        raise ValueError("Frozen fit, evaluator or holdout pin mismatch")
    cases = _market_cases(root, holdout_pin, plan["underlying"])
    sources = _sources(cases)
    discovery = plan["discovery_sources"]
    if discovery[-1]["session_date"] >= sources[0]["session_date"]:
        raise ValueError("Holdout dates must follow all discovery dates")
    fields = ("normalized_training_sha256", "futures_sha256", "options_source_manifest_sha256")
    if {row[key] for row in discovery for key in fields} & {row[key] for row in sources for key in fields}:
        raise ValueError("Confirmed or normalized discovery source reuse")
    daily = {row["session_date"]: (_score(_counts(row), plan) | _diagnostics(_counts(row), plan))
             for row in cases}
    counts = summarize_regime_counts([_counts(row) for row in cases])
    pooled = _score(counts, plan) | _diagnostics(counts, plan)
    outcomes = [row["outcome"] for row in daily.values()] + [pooled["outcome"]]
    disposition = ("REJECT" if "REJECT" in outcomes else
                   "FURTHER_PRIVATE_RESEARCH_ONLY" if all(x == "BEATS_POOLED_AND_NEUTRAL" for x in outcomes)
                   else "INSUFFICIENT_EVIDENCE")
    result = {"schema": SCHEMA, "fit_id": fit_id, "fit_sha256": fit_sha256,
              "underlying": plan["underlying"], "holdout_index_sha256": holdout_pin,
              "holdout_sources": sources, "daily": daily, "pooled": pooled, "disposition": disposition,
              "independent_test_verified": False, "market_data_authenticated": False,
              "options_pnl_verified": False, "strategy_promotion_authorized": False,
              "paper_order_authorized": False, "live_trading_authorized": False, "broker_orders_transmitted": 0}
    identity = _digest([SCHEMA, "result", fit_id])
    return {**result, "result_id": identity, "result_sha256": _digest(result),
            "added": _save(store, identity, RESULT_TOPIC, result)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="phase", required=True)
    fit = commands.add_parser("fit")
    evaluate = commands.add_parser("evaluate")
    for command in (fit, evaluate):
        command.add_argument("--root", required=True, type=Path)
        command.add_argument("--memory", required=True, type=Path)
        command.add_argument("--holdout-sha256", required=True)
    fit.add_argument("--discovery-sha256", required=True)
    fit.add_argument("--underlying", required=True, choices=MARKETS)
    evaluate.add_argument("--fit-id", required=True)
    evaluate.add_argument("--fit-sha256", required=True)
    args = vars(parser.parse_args(argv))
    phase = args.pop("phase")
    try:
        report = (run_fit if phase == "fit" else run_evaluate)(**args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, RuntimeError, sqlite3.Error):
        print(json.dumps({"status": "BLOCKED", "paper_order_authorized": False,
                          "live_trading_authorized": False, "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
