"""Private multi-session calibration fit and frozen evaluation.

Calibrates the probability that the existing Stage60 directional call is correct,
not a probability of option profitability. Uses only locally validated counts.
No market source attestation, external fetch, model deployment or trading.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from fractions import Fraction
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from scripts.inspect_fo_historical_coverage import _root, _hash, _validate_oos, inspect_historical_coverage
from scripts.review_fo_weakness_hypotheses import _cohort
from scripts.run_stage44_historical_fo_catalog import _safe_child
from nexus_titan.data.fo_manifest import iso_date, read_manifest, require_fields
from nexus_titan.research.fo_regime_review import _digest
from nexus_titan.research.stage60_purged_oos import summarize_regime_counts
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore

LEGACY_SCHEMA = "titan.fo.session-calibration.v1"
SCHEMA = "titan.fo.session-calibration.v2"
FIT_TOPIC = "fo-session-calibration-fit"
RESULT_TOPIC = "fo-session-calibration-result"
MIN_CALLS = 30
MIN_DATES = 2


def _json(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _evaluator_sha256():
    modules = (
        "scripts.run_fo_session_calibration", "scripts.inspect_fo_historical_coverage",
        "scripts.run_fo_local_intake", "nexus_titan.data.stage59_futures_history",
        "nexus_titan.research.stage60_purged_oos",
    )
    sources = {}
    for name in modules:
        spec = find_spec(name)
        source = spec.loader.get_source(name) if spec and spec.loader else None
        if source is None:
            raise ValueError("Calibration evaluator source unavailable")
        sources[name] = _digest(source)
    return _digest(sources)


def _identity(report):
    keys, _ = _cohort(report)
    markets = {u for u, _ in keys}
    if len(markets) != 1:
        raise ValueError("One market per calibration campaign required")
    rows = []
    for case in sorted(report["cases"], key=lambda x: x["session_date"]):
        # Coverage runner has already verified each full grid. Reconcile local
        # directional counts again before using them in the fit.
        _validate_oos(case)
        rows.append({k: case[k] for k in ("underlying", "session_date", "futures_sha256",
                                          "options_source_manifest_sha256")})
    return next(iter(markets)), rows


def _counts(report):
    combined = {}
    for case in report["cases"]:
        for regime, row in case["directional_oos"]["origin_regimes"]["by_regime"].items():
            n, c = combined.get(regime, (0, 0))
            combined[regime] = (n + row["directional_predictions"], c + row["correct_directions"])
    return combined


def _schedule(raw, market, last):
    require_fields(raw, ("schema", "validation_sessions"), ("validation_coverage_sha256",))
    if raw["schema"] != "titan.fo.calibration-schedule.v1":
        raise ValueError("Invalid calibration schedule")
    rows = raw["validation_sessions"]
    if type(rows) is not list or not MIN_DATES <= len(rows) <= 12:
        raise ValueError("Two to twelve later sessions required")
    dates = []
    for row in rows:
        require_fields(row, ("underlying", "session_date"))
        if row["underlying"] != market:
            raise ValueError("Calibration schedule market mismatch")
        day = iso_date(row["session_date"])
        if day <= last:
            raise ValueError("Validation sessions must follow discovery")
        dates.append(day.isoformat())
    if len(set(dates)) != len(dates) or dates != sorted(dates):
        raise ValueError("Validation dates must be unique and chronological")
    coverage_pin = _hash(raw["validation_coverage_sha256"]) if "validation_coverage_sha256" in raw else None
    return dates, coverage_pin


def _load(store, identity, topic):
    row = store.get_learning(identity)
    if row is None:
        return None
    body = json.loads(row.content)
    if (row.topic != topic or row.source != _digest(body) or row.confidence != 0.0
            or row.tags != ("research-only", topic) or body.get("schema") not in (LEGACY_SCHEMA, SCHEMA)):
        raise ValueError("Calibration memory integrity mismatch")
    return body


def _save(store, identity, topic, body):
    prior = _load(store, identity, topic)
    if prior is not None:
        if prior != body:
            raise ValueError("Frozen calibration checkpoint cannot be replaced")
        return False
    rec = LearningRecord(identity, topic, _json(body), _digest(body),
                         datetime.now(timezone.utc).isoformat(), 0.0,
                         "Locally derived directional correctness calibration, research only.",
                         ("research-only", topic))
    added = store.add_learnings_once([rec])
    if _load(store, identity, topic) != body:
        raise ValueError("Conflicting calibration checkpoint")
    return bool(added)


def _fit(report, schedule):
    market, sources = _identity(report)
    if len(sources) < MIN_DATES:
        raise ValueError("At least two discovery sessions required")
    dates, coverage_pin = _schedule(schedule, market, iso_date(sources[-1]["session_date"]))
    counts = _counts(report)
    support = {regime: 0 for regime in counts}
    for case in report["cases"]:
        for regime, row in case["directional_oos"]["origin_regimes"]["by_regime"].items():
            support[regime] += int(row["directional_predictions"] > 0)
    rates = {r: [c+1, n+2] for r, (n,c) in sorted(counts.items())
             if n >= MIN_CALLS and support[r] >= MIN_DATES}
    total = sum(counts[r][0] for r in rates)
    correct = sum(counts[r][1] for r in rates)
    evaluator = _evaluator_sha256()
    identity = _digest([SCHEMA, "fit", market, sources, evaluator])
    plan = {"schema": SCHEMA, "fit_id": identity, "underlying": market,
            "discovery_sources": sources, "discovery_coverage_sha256": report["coverage_manifest_sha256"],
            "evaluator_sha256": evaluator, "validation_dates": dates,
            "validation_coverage_pin": coverage_pin, "regime_rates": rates,
            "discovery_support": {r: {"calls": n, "correct": c, "sessions": support[r]}
                                  for r, (n, c) in sorted(counts.items())},
            "pooled_rate": [correct+1, total+2] if total else None,
            "fit_calls": total, "fit_sessions": len(sources), "minimum_matched_calls": MIN_CALLS,
            "minimum_matched_fraction": "1/2", "minimum_sessions": MIN_DATES,
            "target": "STAGE60_DIRECTIONAL_CALL_CORRECT",
            "strategy_promotion_authorized": False, "live_trading_authorized": False}
    return identity, plan


def _score(rows, plan):
    n = sum(r["directional_predictions"] for r in rows.values())
    matched = 0
    fitted = pooled = neutral = Fraction()
    for regime, row in rows.items():
        if regime not in plan["regime_rates"]:
            continue
        calls, hits = row["directional_predictions"], row["correct_directions"]
        p, q = Fraction(*plan["regime_rates"][regime]), Fraction(*plan["pooled_rate"])
        matched += calls
        fitted += hits*(1-p)**2 + (calls-hits)*p**2
        pooled += hits*(1-q)**2 + (calls-hits)*q**2
        neutral += Fraction(calls, 4)
    sufficient = matched >= MIN_CALLS and 2*matched >= n
    outcome = ("INSUFFICIENT_COVERAGE" if not sufficient else
               "BEATS_POOLED_AND_NEUTRAL" if fitted < pooled and fitted < neutral else "REJECT")
    return {"directional_calls": n, "matched_calls": matched, "unmatched_calls": n-matched,
            "fitted_brier": float(fitted/matched) if matched else None,
            "pooled_brier": float(pooled/matched) if matched else None,
            "neutral_brier": float(neutral/matched) if matched else None, "outcome": outcome}


def _diagnostics(rows, plan):
    labels = hits = calls = 0
    regimes = {}
    for regime, row in sorted(rows.items()):
        expected, n, correct = (row[k] for k in (
            "candidate_labels", "directional_predictions", "correct_directions",
        ))
        labels += expected
        calls += n
        hits += correct
        regimes[regime] = {
            "calls": n, "correct": correct,
            "directional_accuracy": correct / n if n else None,
            "fitted_probability": (float(Fraction(*plan["regime_rates"][regime]))
                                   if regime in plan["regime_rates"] else None),
        }
    return {"candidate_labels": labels, "correct_directions": hits,
            "directional_accuracy": hits / calls if calls else None,
            "signal_coverage": calls / labels if labels else None, "by_regime": regimes}


def _evaluate(plan, report):
    market, sources = _identity(report)
    if market != plan["underlying"] or [r["session_date"] for r in sources] != plan["validation_dates"]:
        raise ValueError("Validation market or registered schedule mismatch")
    fields = ("futures_sha256", "options_source_manifest_sha256")
    before = {r[k] for r in plan["discovery_sources"] for k in fields}
    after = {r[k] for r in sources for k in fields}
    if before & after:
        raise ValueError("Discovery source reuse")
    daily = {case["session_date"]: _score(case["directional_oos"]["origin_regimes"]["by_regime"], plan)
             for case in report["cases"]}
    counts = _counts(report)
    pooled = _score({r: {"directional_predictions": n, "correct_directions": c}
                     for r, (n,c) in counts.items()}, plan)
    verdicts = [v["outcome"] for v in daily.values()] + [pooled["outcome"]]
    outcome = ("REJECT" if "REJECT" in verdicts else
               "FURTHER_PRIVATE_RESEARCH_ONLY" if all(v == "BEATS_POOLED_AND_NEUTRAL" for v in verdicts)
               else "INSUFFICIENT_EVIDENCE")
    result = {"schema": plan["schema"], "fit_id": plan["fit_id"], "fit_sha256": _digest(plan),
            "validation_sources": sources, "validation_coverage_sha256": report["coverage_manifest_sha256"],
            "daily": daily, "pooled": pooled, "disposition": outcome,
            "model_parameters_updated_in_production": False,
            "independent_test_verified": False, "vendor_authenticated": False,
            "option_pnl_verified": False, "strategy_promotion_authorized": False,
            "paper_order_authorized": False, "live_trading_authorized": False,
            "broker_orders_transmitted": 0}
    if plan["schema"] == SCHEMA:
        rows = [(case["session_date"], case["directional_oos"]["origin_regimes"]["by_regime"])
                for case in report["cases"]]
        for day, counts in rows:
            daily[day].update(_diagnostics(counts, plan))
        pooled.update(_diagnostics(summarize_regime_counts([counts for _, counts in rows]), plan))
        result.update(evaluator_sha256=plan["evaluator_sha256"],
                      validation_coverage_pinned_at_fit=plan["validation_coverage_pin"] is not None)
    return result


def run_fit(root, *, discovery_directory, discovery_sha256, schedule_name, schedule_sha256, memory):
    root = _root(root)
    directory = _safe_child(root, discovery_directory)
    schedule_path = _safe_child(root, schedule_name)
    schedule, pin = read_manifest(schedule_path)
    if pin != _hash(schedule_sha256):
        raise ValueError("Schedule pin mismatch")
    report = inspect_historical_coverage(directory, expected_sha256=_hash(discovery_sha256))
    identity, plan = _fit(report, schedule)
    if (inspect_historical_coverage(directory, expected_sha256=discovery_sha256) != report
            or read_manifest(schedule_path)[1] != pin):
        raise ValueError("Discovery inputs changed during fit")
    added = _save(LearningStore(memory), identity, FIT_TOPIC, plan)
    return {"status": "FROZEN_CALIBRATION_RESEARCH_ONLY", "fit_id": identity,
            "fit_sha256": _digest(plan), "plan": plan, "added": added}


def run_evaluate(root, *, validation_directory, validation_sha256, fit_id, fit_sha256, memory):
    root = _root(root)
    directory = _safe_child(root, validation_directory)
    store = LearningStore(memory)
    plan = _load(store, _hash(fit_id), FIT_TOPIC)
    if plan is None or _digest(plan) != _hash(fit_sha256) or plan["fit_id"] != fit_id:
        raise ValueError("Frozen fit pin mismatch")
    source_identity = [plan["schema"], "fit", plan["underlying"], plan["discovery_sources"]]
    validation_sha256 = _hash(validation_sha256)
    if plan["schema"] == SCHEMA:
        if plan["evaluator_sha256"] != _evaluator_sha256():
            raise ValueError("Frozen evaluator pin mismatch")
        source_identity.append(plan["evaluator_sha256"])
        if plan["validation_coverage_pin"] not in (None, validation_sha256):
            raise ValueError("Frozen validation coverage pin mismatch")
    if fit_id != _digest(source_identity):
        raise ValueError("Frozen fit identity mismatch")
    report = inspect_historical_coverage(directory, expected_sha256=validation_sha256)
    result = _evaluate(plan, report)
    if inspect_historical_coverage(directory, expected_sha256=validation_sha256) != report:
        raise ValueError("Validation inputs changed")
    identity = _digest([plan["schema"], "result", fit_id])
    added = _save(store, identity, RESULT_TOPIC, result)
    return {**result, "result_id": identity, "result_sha256": _digest(result), "added": added}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="phase", required=True)
    fit = commands.add_parser("fit")
    evaluate = commands.add_parser("evaluate")
    for parser in (fit, evaluate):
        parser.add_argument("--root", required=True, type=Path)
        parser.add_argument("--memory", required=True, type=Path)
    for key in ("discovery-directory", "discovery-sha256", "schedule-name", "schedule-sha256"):
        fit.add_argument("--"+key, required=True)
    for key in ("validation-directory", "validation-sha256", "fit-id", "fit-sha256"):
        evaluate.add_argument("--"+key, required=True)
    args = vars(p.parse_args(argv))
    phase = args.pop("phase")
    try:
        result = (run_fit if phase == "fit" else run_evaluate)(**args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            RuntimeError, sqlite3.Error) as exc:
        print(json.dumps({"status": "BLOCKED", "failure_type": type(exc).__name__,
                          "live_trading_authorized": False, "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
