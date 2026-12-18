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
from typing import get_args

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.inspect_fo_cross_batch_coverage import run as inspect_coverage
from scripts.inspect_fo_historical_coverage import _hash
from scripts.run_fo_session_calibration import (
    MIN_CALLS, MIN_DATES, _diagnostics, _digest, _evaluator_sha256, _json, _score,
)
from nexus_titan.research.stage60_purged_oos import REGIME_NAMES, summarize_regime_counts
from nexus_titan.data.fo_manifest import iso_date
from nexus_titan.data.provenance import DatasetClass
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore

SCHEMA = "titan.fo.cross-batch-calibration.v2"
FIT_TOPIC = "fo-cross-batch-calibration-fit"
RESULT_TOPIC = "fo-cross-batch-calibration-result"
HOLDOUT_TOPIC = "fo-cross-batch-holdout-consumption"
HOLDOUT_SCHEMA = "titan.fo.holdout-consumption.v1"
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
    classes = {claim for case in cases for claim in case["declared_dataset_classes"]}
    if len(classes) != 1 or not classes <= set(get_args(DatasetClass)):
        raise ValueError("Training requires one declared dataset class throughout the selected market cohort")
    return cases


def _sources(cases):
    return [{key: row[key] for key in ("session_date", "normalized_training_sha256",
            "futures_sha256", "options_source_manifest_sha256")} for row in cases]


def _counts(case):
    return case["directional_oos"]["origin_regimes"]["by_regime"]


def _fit_id(market, sources, evaluator):
    # Source encoding and index layout cannot register another fit of the same series.
    return _digest([SCHEMA, "fit", market, sorted(row["normalized_training_sha256"] for row in sources), evaluator])


def _validate_plan(plan):
    """Check stored fit economics and scope; a content hash is not authentication."""
    keys = {"schema", "fit_id", "underlying", "target", "discovery_index_sha256",
            "holdout_index_sha256", "evaluator_sha256", "discovery_sources",
            "declared_dataset_class", "fit_calls", "fit_sessions", "regime_rates", "pooled_rate",
            "regime_support_sessions", "strategy_promotion_authorized",
            "paper_order_authorized", "live_trading_authorized", "broker_orders_transmitted"}
    if (type(plan) is not dict or set(plan) != keys or plan["schema"] != SCHEMA
            or plan["declared_dataset_class"] not in get_args(DatasetClass)
            or plan["underlying"] not in MARKETS
            or plan["target"] != "STAGE60_DIRECTIONAL_CALL_CORRECT"
            or any(plan[k] is not False for k in ("strategy_promotion_authorized",
                "paper_order_authorized", "live_trading_authorized"))
            or type(plan["broker_orders_transmitted"]) is not int
            or plan["broker_orders_transmitted"] != 0):
        raise ValueError("Invalid frozen fit scope")
    for field in ("fit_id", "discovery_index_sha256", "holdout_index_sha256", "evaluator_sha256"):
        _hash(plan[field])
    if plan["discovery_index_sha256"] == plan["holdout_index_sha256"]:
        raise ValueError("Frozen fit indexes must differ")
    sources = plan["discovery_sources"]
    sessions = plan["fit_sessions"]
    if (type(sessions) is not int or not MIN_DATES <= sessions <= 192
            or type(sources) is not list or len(sources) != sessions):
        raise ValueError("Invalid frozen fit session count")
    dates, pins = [], set()
    source_fields = ("normalized_training_sha256", "futures_sha256", "options_source_manifest_sha256")
    for row in sources:
        if type(row) is not dict or set(row) != {"session_date", *source_fields}:
            raise ValueError("Invalid frozen source inventory")
        dates.append(iso_date(row["session_date"]))
        for field in source_fields:
            pin = _hash(row[field])
            if pin in pins:
                raise ValueError("Duplicate frozen fit source")
            pins.add(pin)
    if dates != sorted(set(dates)):
        raise ValueError("Frozen fit session chronology invalid")
    rates, support = plan["regime_rates"], plan["regime_support_sessions"]
    if (type(rates) is not dict or type(support) is not dict
            or not set(support) <= set(REGIME_NAMES) or not set(rates) <= set(support)
            or any(type(v) is not int or not 1 <= v <= sessions for v in support.values())):
        raise ValueError("Invalid frozen fit regime support")
    total = correct = 0
    for regime, rate in rates.items():
        if (type(rate) is not list or len(rate) != 2
                or any(type(v) is not int for v in rate)):
            raise ValueError("Invalid frozen fit probability")
        hits, calls = rate[0] - 1, rate[1] - 2
        if (support[regime] < MIN_DATES or not MIN_CALLS <= calls <= 232*support[regime]
                or not 0 <= hits <= calls or calls < support[regime]):
            raise ValueError("Invalid frozen fit sample counts")
        total += calls
        correct += hits
    pooled = [correct+1, total+2] if total else None
    if (type(plan["fit_calls"]) is not int or plan["fit_calls"] != total
            or total > 232*sessions or plan["pooled_rate"] != pooled
            or (pooled is not None and (type(plan["pooled_rate"]) is not list
                or any(type(v) is not int for v in plan["pooled_rate"])))):
        raise ValueError("Frozen fit pooled counts inconsistent")
    if plan["fit_id"] != _fit_id(plan["underlying"], sources, plan["evaluator_sha256"]):
        raise ValueError("Frozen fit identity mismatch")


def _record(identity, topic, body, now):
    return LearningRecord(identity, topic, _json(body), _digest(body), now,
        0.0, "Local directional calibration and negative evidence, research only.", ("research-only", topic))


def _checkpoint_phase(store, rows, market, sources, *, discovery):
    """Check the opposite phase's original receipts and write under one SQLite lock.

    Read prior-version receipts too. The shared store permits repeated discovery,
    while the existing consumption keys keep each holdout exclusive to one fit.
    """
    opposite_topic = RESULT_TOPIC if discovery else FIT_TOPIC
    source_field = "holdout_sources" if discovery else "discovery_sources"
    fields = ("session_date", "normalized_training_sha256")
    incoming = {(field, source[field]) for source in sources for field in fields}
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        for row in db.execute("SELECT content,source FROM learnings WHERE topic=?", (opposite_topic,)):
            prior = json.loads(row["content"])
            if _digest(prior) != row["source"] or prior["underlying"] not in MARKETS:
                raise ValueError("Archived calibration receipt integrity mismatch")
            if prior["underlying"] == market and any(
                (field, source[field]) in incoming for source in prior[source_field] for field in fields
            ):
                raise ValueError("Discovery and holdout evidence overlap across local experiments")
        return bool(store._checkpoint_records(db, rows))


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
            "declared_dataset_class": cases[0]["declared_dataset_classes"][0],
            "fit_calls": total, "fit_sessions": len(cases), "regime_rates": rates,
            "pooled_rate": [correct + 1, total + 2] if total else None,
            "regime_support_sessions": dict(sorted(days.items())),
            "strategy_promotion_authorized": False, "paper_order_authorized": False,
            "live_trading_authorized": False, "broker_orders_transmitted": 0}
    _validate_plan(plan)
    record = _record(fit_id, FIT_TOPIC, plan, datetime.now(timezone.utc).isoformat())
    added = _checkpoint_phase(LearningStore(memory), [record], underlying, sources, discovery=True)
    return {"status": "FROZEN_CROSS_BATCH_CALIBRATION", "fit_id": fit_id,
            "fit_sha256": _digest(plan), "plan": plan, "added": added}


def _commit_evaluation(store, result, identity):
    """Atomically record one evaluation and exclusive local holdout consumption.

    These keys deliberately exclude the evaluator version, fit identity and
    index layout. Same-market dates and normalized closes cannot be credited
    to a different fit in this database, including rejected evaluations.
    This is not independent holdout custody or a cross-database registry.
    """
    now = datetime.now(timezone.utc).isoformat()
    rows = [_record(identity, RESULT_TOPIC, result, now)]
    for source in result["holdout_sources"]:
        for field in ("session_date", "normalized_training_sha256"):
            key = _digest([HOLDOUT_SCHEMA, result["underlying"], field, source[field]])
            body = {"schema": HOLDOUT_SCHEMA, "underlying": result["underlying"],
                    "key_type": field, "key_value": source[field],
                    "fit_id": result["fit_id"], "evaluation_id": identity,
                    "source": source, "strategy_promotion_authorized": False,
                    "live_trading_authorized": False}
            rows.append(_record(key, HOLDOUT_TOPIC, body, now))
    try:
        added = _checkpoint_phase(store, rows, result["underlying"], result["holdout_sources"], discovery=False)
    except ValueError as exc:
        raise ValueError("Holdout consumption or evaluation conflicts with existing local evidence") from exc
    return bool(added)


def run_evaluate(root, *, holdout_sha256, fit_id, fit_sha256, memory):
    holdout_pin = _hash(holdout_sha256)
    store = LearningStore(memory)
    record = store.get_learning(_hash(fit_id))
    if (record is None or record.topic != FIT_TOPIC or record.source != _hash(fit_sha256)
            or record.confidence != 0.0 or record.tags != ("research-only", FIT_TOPIC)):
        raise ValueError("Frozen cross-batch fit missing or pin mismatch")
    plan = json.loads(record.content)
    _validate_plan(plan)
    if (plan["schema"] != SCHEMA or _digest(plan) != fit_sha256
            or plan["fit_id"] != fit_id
            or plan["evaluator_sha256"] != _evaluator()
            or fit_id != _fit_id(plan["underlying"], plan["discovery_sources"], plan["evaluator_sha256"])
            or plan["holdout_index_sha256"] != holdout_pin):
        raise ValueError("Frozen fit, evaluator or holdout pin mismatch")
    cases = _market_cases(root, holdout_pin, plan["underlying"])
    if cases[0]["declared_dataset_classes"][0] != plan["declared_dataset_class"]:
        raise ValueError("Discovery and holdout declared dataset classes differ")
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
              "declared_dataset_class": plan["declared_dataset_class"],
              "independent_test_verified": False, "market_data_authenticated": False,
              "options_pnl_verified": False, "strategy_promotion_authorized": False,
              "paper_order_authorized": False, "live_trading_authorized": False, "broker_orders_transmitted": 0}
    identity = _digest([SCHEMA, "result", fit_id])
    return {**result, "result_id": identity, "result_sha256": _digest(result),
            "added": _commit_evaluation(store, result, identity)}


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
