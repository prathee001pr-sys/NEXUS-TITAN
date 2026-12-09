"""Freeze one completed evolutionary selection before reviewing a later data window.

Local, research-only protocol: it cannot prove that a human has never viewed
the holdout, authenticate exchange data or authorize trading. Ablations are
diagnostic only and cannot replace the frozen candidate.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

from .engine import LearningRecord
from .research_campaign import _digest, _json, _normalize, _evidence, _evaluator_fingerprint
from . import parameter_evolution as evo

SCHEMA = "titan.evolve.frozen-holdout.v1"
PLAN = "fo-frozen-holdout-plan"
RESULT = "fo-frozen-holdout-result"


def _sha(value):
    if type(value) is not str or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise ValueError("Canonical SHA-256 pin required")
    return value


def _fingerprint():
    return _digest([_evaluator_fingerprint(),
                    hashlib.sha256(Path(evo.__file__).read_bytes()).hexdigest(),
                    hashlib.sha256(Path(__file__).read_bytes()).hexdigest()])


def _read(store, identity, topic):
    row = store.get_learning(identity)
    if row is None:
        return None
    body = json.loads(row.content)
    if (row.topic != topic or row.source != _digest(body) or row.confidence != 0.0
            or row.tags != ("research-only", topic) or body.get("schema") != SCHEMA):
        raise ValueError("Holdout checkpoint integrity mismatch")
    return body


def _write(store, identity, topic, body):
    existing = _read(store, identity, topic)
    if existing is not None:
        if existing != body:
            raise ValueError("Frozen holdout checkpoint cannot be changed")
        return False
    row = LearningRecord(identity, topic, _json(body), _digest(body),
                         datetime.now(timezone.utc).isoformat(), 0.0,
                         "Local research only; no independent source or operator attestation.",
                         ("research-only", topic))
    store.add_learnings_once([row])
    if _read(store, identity, topic) != body:
        raise ValueError("Conflicting frozen holdout checkpoint")
    return True


def freeze_holdout_candidate(store, discovery_candles, *, campaign_settings,
                             holdout_data_sha256, embargo_minutes=1440):
    """Advance discovery only; freeze the first Pareto candidate after completion.

    This function sees no holdout rows. The caller must retain the plan pin
    outside the editable database and keep the later data genuinely blind.
    """
    if type(campaign_settings) is not dict:
        raise ValueError("Explicit discovery campaign settings required")
    holdout_pin = _sha(holdout_data_sha256)
    if type(embargo_minutes) is not int or not 1440 <= embargo_minutes <= 43200:
        raise ValueError("Holdout embargo must be 1 to 30 days")
    data = _normalize(discovery_candles)
    if _digest(data) == holdout_pin:
        raise ValueError("Discovery and holdout data must differ")
    settings = dict(campaign_settings)
    report = evo.run_parameter_evolution(store, data, **settings)
    if report["status"] != "COMPLETE":
        return {"status": "DISCOVERY_INCOMPLETE", "campaign_id": report["campaign_id"],
                "strategy_promotion_authorized": False}
    if not report["pareto_trial_ids"]:
        return {"status": "NO_ELIGIBLE_CANDIDATE", "campaign_id": report["campaign_id"],
                "strategy_promotion_authorized": False}
    trial_id = report["pareto_trial_ids"][0]
    chosen = next(t for t in report["results"] if t["trial_id"] == trial_id)
    scope = report["scope"]
    if evo._load(store, scope, report["campaign_id"], chosen["spec"]) != chosen:
        raise ValueError("Selected discovery evidence cannot be reconciled")
    identity = _digest([SCHEMA, "plan", report["campaign_id"]])
    plan = {"schema": SCHEMA, "campaign_id": report["campaign_id"],
            "discovery_scope": scope, "discovery_end": data[-1]["timestamp"],
            "holdout_data_sha256": holdout_pin, "embargo_minutes": embargo_minutes,
            "trial_id": trial_id, "spec": chosen["spec"], "trial_sha256": _digest(chosen),
            "evaluator_sha256": _fingerprint(),
            "strategy_promotion_authorized": False}
    added = _write(store, identity, PLAN, plan)
    return {"status": "FROZEN", "plan_id": identity, "plan_sha256": _digest(plan),
            "plan": plan, "added": added, "strategy_promotion_authorized": False}


def evaluate_frozen_holdout(store, holdout_candles, *, plan_id, plan_sha256):
    """Evaluate fixed baseline and candidate plus diagnostic one-axis ablations.

    Replaying the same plan returns its original receipt. No reselection occurs.
    The existing walk-forward engine uses the earlier part of the later dataset
    for warm-up/train diagnostics; only its three OOS folds are compared.
    """
    _sha(plan_id)
    _sha(plan_sha256)
    plan = _read(store, plan_id, PLAN)
    if (plan is None or _digest(plan) != plan_sha256
            or plan_id != _digest([SCHEMA, "plan", plan["campaign_id"]])
            or plan["evaluator_sha256"] != _fingerprint()):
        raise ValueError("Frozen plan pin or evaluator mismatch")
    scope = plan["discovery_scope"]
    if _digest(scope) != plan["campaign_id"]:
        raise ValueError("Discovery scope mismatch")
    selected = evo._load(store, scope, plan["campaign_id"], plan["spec"])
    if (selected is None or selected["trial_id"] != plan["trial_id"]
            or _digest(selected) != plan["trial_sha256"]
            or selected["review"]["disposition"] != "FURTHER_RESEARCH_ONLY"):
        raise ValueError("Frozen discovery candidate evidence mismatch")
    data = _normalize(holdout_candles)
    if _digest(data) != plan["holdout_data_sha256"]:
        raise ValueError("Holdout data digest mismatch")
    first = datetime.fromisoformat(data[0]["timestamp"])
    last = datetime.fromisoformat(plan["discovery_end"])
    if first-last < timedelta(minutes=plan["embargo_minutes"]):
        raise ValueError("Holdout chronology or embargo violation")
    identity = _digest([SCHEMA, "result", plan_id])
    existing = _read(store, identity, RESULT)
    if existing is not None:
        if (existing.get("plan_sha256") != plan_sha256
                or existing.get("trial_id") != plan["trial_id"]
                or existing.get("holdout_data_sha256") != plan["holdout_data_sha256"]
                or any(existing.get(flag) is not False for flag in (
                    "candidate_reselected", "independent_test_verified",
                    "strategy_promotion_authorized", "paper_order_authorized",
                    "live_trading_authorized"))
                or type(existing.get("broker_orders_transmitted")) is not int
                or existing["broker_orders_transmitted"] != 0):
            raise ValueError("Holdout result plan or authority mismatch")
        family, instrument = scope["family"], scope["instrument_type"]
        baseline = _evidence(existing.get("baseline"), family, instrument)
        candidate = _evidence(existing.get("candidate"), family, instrument)
        expected_review = evo._review(baseline, candidate, scope["min_oos_trades"])
        expected_disposition = ("FURTHER_INDEPENDENT_REVIEW_ONLY"
                                if expected_review["disposition"] == "FURTHER_RESEARCH_ONLY"
                                else "REJECTED_OR_INSUFFICIENT")
        if (existing.get("review") != expected_review
                or existing.get("disposition") != expected_disposition):
            raise ValueError("Holdout result review mismatch")
        return {**existing, "result_id": identity, "result_sha256": _digest(existing), "added": False}
    family, instrument = scope["family"], scope["instrument_type"]
    defaults, params = scope["default_parameters"], plan["spec"]["parameters"]

    def measure(values):
        return _evidence(asdict(evo._evaluate(family, values, data, scope["options"])), family, instrument)

    baseline, candidate = measure(defaults), measure(params)
    review = evo._review(baseline, candidate, scope["min_oos_trades"])
    ablations = []
    for key in sorted(params):
        if params[key] == defaults[key]:
            continue
        variant = {**params, key: defaults[key]}
        observed = baseline if variant == defaults else measure(variant)
        ablations.append({"restored_axis": key, "parameters": variant,
                          "evidence": asdict(observed),
                          "candidate_minus_ablation_return": round(
                              candidate.compounded_oos_return_pct-observed.compounded_oos_return_pct, 8)})
    result = {"schema": SCHEMA, "plan_sha256": plan_sha256, "trial_id": plan["trial_id"],
              "holdout_data_sha256": plan["holdout_data_sha256"],
              "baseline": asdict(baseline), "candidate": asdict(candidate), "review": review,
              "ablations": ablations,
              "disposition": ("FURTHER_INDEPENDENT_REVIEW_ONLY"
                              if review["disposition"] == "FURTHER_RESEARCH_ONLY"
                              else "REJECTED_OR_INSUFFICIENT"),
              "candidate_reselected": False, "independent_test_verified": False,
              "strategy_promotion_authorized": False, "paper_order_authorized": False,
              "live_trading_authorized": False, "broker_orders_transmitted": 0}
    # Canonical JSON roundtrip makes tuple-valued evidence replay-stable.
    result = json.loads(_json(result))
    added = _write(store, identity, RESULT, result)
    return {**result, "result_id": identity, "result_sha256": _digest(result), "added": added}
