"""Two-generation, research-only mutation of allow-listed strategy parameters.

No generated Python, external model, dynamic imports from inputs, trading
permissions or execution hooks. Adaptive selection reuses the same historical
data; Pareto candidates require a separate, untouched evaluation later.
"""
from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from .engine import LearningRecord, LearningStore
from .research_campaign import _digest, _json, _normalize, _number, _evaluator_fingerprint, _evidence
from .experimentation import StrategyEvidence
from nexus_titan.research.v6_strategies import AVAILABLE_STRATEGIES
from nexus_titan.research.v6_validation import rolling_walk_forward_validation

SCHEMA = "titan.evolve.parameter-evolution.v1"
TOPIC = "fo-parameter-evolution-trial"
# Two bounded axes per family. Values and mutation sizes are research policy,
# not inputs that the candidate can modify. All are integer grid coordinates.
AXES = {
    "sma": (("fast_period", 2, 12, 2), ("slow_period", 14, 36, 4)),
    "ema": (("fast_period", 3, 15, 2), ("slow_period", 17, 37, 4)),
    "rsi": (("period", 6, 24, 4), ("oversold", 20, 40, 5)),
    "rsi_momentum": (("period", 6, 24, 4), ("midline", 40, 60, 5)),
    "macd": (("fast_period", 6, 18, 3), ("slow_period", 22, 38, 4)),
    "bollinger": (("period", 10, 32, 5), ("num_std", 1.0, 3.0, 0.5)),
    "atr_channel": (("ema_period", 7, 25, 4), ("atr_multiplier", 0.6, 1.8, 0.2)),
    "regime_adaptive": (("fast_ema", 4, 14, 2), ("slow_ema", 17, 33, 4)),
}


def _default(family):
    strategy = AVAILABLE_STRATEGIES[family]()
    return {key: getattr(strategy, key) for key, *_ in AXES[family]}


def _neighbors(family, params):
    result = []
    for key, low, high, step in AXES[family]:
        for sign in (-1, 1):
            value = round(params[key] + sign * step, 8)
            if type(params[key]) is int:
                value = int(value)
            if low <= value <= high:
                result.append({**params, key: value})
    return result


def _evaluate(family, params, data, options):
    template = replace(AVAILABLE_STRATEGIES[family](), **params)
    results, report = rolling_walk_forward_validation(
        data, lambda _train: (lambda index, rows: template.get_signal(index, rows)),
        num_folds=3, warmup_lookback=64, min_trades_gate=1, **options)
    return StrategyEvidence(family, template.name, report.compounded_oos_return_pct,
        report.total_oos_trades, max((x.max_drawdown_percent for x in results), default=0.0),
        report.confidence_verdict, tuple(x.out_of_sample_return_pct for x in report.folds),
        "INDIAN_STATUTORY", options["instrument_type"])


def _review(baseline, candidate, minimum):
    reasons = []
    if min(baseline.total_oos_trades, candidate.total_oos_trades) < minimum:
        reasons.append("INSUFFICIENT_TRADES")
    if candidate.validation_verdict != "ROBUST_CANDIDATE":
        reasons.append("UNSTABLE_FOLDS")
    gain = candidate.compounded_oos_return_pct - baseline.compounded_oos_return_pct
    if gain <= 0:
        reasons.append("NO_RETURN_IMPROVEMENT")
    if candidate.worst_fold_drawdown_pct > baseline.worst_fold_drawdown_pct:
        reasons.append("DRAWDOWN_REGRESSION")
    fold_gain = min(c-b for b, c in zip(baseline.fold_returns_pct, candidate.fold_returns_pct))
    if fold_gain < 0:
        reasons.append("FOLD_REGRESSION")
    return {"disposition": "REJECTED_OR_INSUFFICIENT" if reasons else "FURTHER_RESEARCH_ONLY",
            "reasons": reasons, "return_gain": round(gain, 8),
            "worst_fold_gain": round(fold_gain, 8),
            "drawdown": candidate.worst_fold_drawdown_pct}


def _frontier(trials):
    eligible = [x for x in trials if x["review"]["disposition"] == "FURTHER_RESEARCH_ONLY"]
    def objectives(row):
        r = row["review"]
        return r["return_gain"], r["worst_fold_gain"], -r["drawdown"]
    def dominates(a, b):
        av, bv = objectives(a), objectives(b)
        return all(x >= y for x, y in zip(av, bv)) and any(x > y for x, y in zip(av, bv))
    return sorted([r for r in eligible if not any(dominates(other, r) for other in eligible)],
                  key=lambda r: (-r["review"]["worst_fold_gain"], r["review"]["drawdown"],
                                 -r["review"]["return_gain"], r["trial_id"]))


def _record_id(scope_id, spec):
    return _digest([SCHEMA, scope_id, spec])


def _load(store, scope, scope_id, spec):
    identity = _record_id(scope_id, spec)
    row = store.get_learning(identity)
    if row is None:
        return None
    try:
        body = json.loads(row.content)
        canonical = _json(body)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("Evolution checkpoint integrity mismatch") from exc
    if (type(body) is not dict
            or set(body) != {"scope", "spec", "trial_id", "baseline", "candidate", "review"}
            or canonical != row.content
            or row.topic != TOPIC or row.source != _digest(body)
            or row.tags != ("research-only", scope["contract_id"], scope["family"])
            or row.confidence != 0.0 or _json(body.get("scope")) != _json(scope)
            or _json(body.get("spec")) != _json(spec) or body.get("trial_id") != identity):
        raise ValueError("Evolution checkpoint integrity mismatch")
    try:
        baseline = _evidence(body["baseline"], scope["family"], scope["instrument_type"])
        candidate = _evidence(body["candidate"], scope["family"], scope["instrument_type"])
    except (TypeError, ValueError, KeyError, OverflowError) as exc:
        raise ValueError("Evolution checkpoint evidence invalid") from exc
    if _json(body.get("review")) != _json(_review(baseline, candidate, scope["min_oos_trades"])):
        raise ValueError("Evolution checkpoint review mismatch")
    return body


def run_parameter_evolution(store: LearningStore, candles, *, data_sha256: str,
                            contract_id: str, instrument_type: str, family: str,
                            instrument_lot_size: int, starting_capital: float,
                            stop_loss_pct: float, risk_per_trade_pct: float = 1.0,
                            fee_per_side: float = 20.0, slippage_per_side: float = 2.0,
                            min_oos_trades: int = 30, max_new_trials: int = 2):
    """Run up to four new mutations, resume from durable records, max two generations."""
    if type(contract_id) is not str or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", contract_id):
        raise ValueError("A bounded contract ID is required")
    if instrument_type not in ("FUTURES", "OPTIONS") or type(family) is not str or family not in AXES or family not in AVAILABLE_STRATEGIES:
        raise ValueError("Unsupported F&O parameter family")
    if (type(instrument_lot_size) is not int or not 1 <= instrument_lot_size <= 100000
            or type(min_oos_trades) is not int or not 30 <= min_oos_trades <= 100000
            or type(max_new_trials) is not int or not 1 <= max_new_trials <= 4):
        raise ValueError("Invalid lot, sample or trial budget")
    data = _normalize(candles)
    if _digest(data) != data_sha256:
        raise ValueError("Evolution candle digest mismatch")
    options = {"instrument_type": instrument_type, "instrument_lot_size": instrument_lot_size,
               "starting_capital": _number(starting_capital, 1, 1e12),
               "stop_loss_pct": _number(stop_loss_pct, 0.01, 99.99),
               "risk_per_trade_pct": _number(risk_per_trade_pct, 0.01, 1.0),
               "fee_per_side": _number(fee_per_side, 0, 1e6),
               "slippage_per_side": _number(slippage_per_side, 0, 1e6),
               "sizing_mode": "capital_risk", "use_indian_statutory_costs": True}
    defaults = _default(family)
    scope = {"schema": SCHEMA, "data_sha256": data_sha256, "contract_id": contract_id,
             "instrument_type": instrument_type, "family": family, "options": options,
             "min_oos_trades": min_oos_trades, "default_parameters": defaults,
             "evaluator_sha256": _digest([_evaluator_fingerprint(),
                          hashlib.sha256(Path(__file__).read_bytes()).hexdigest()])}
    scope_id = _digest(scope)
    specs = [{"generation": 1, "parent_trial_id": None, "parameters": p}
             for p in _neighbors(family, defaults)]
    trials = []
    new = reused = 0
    baseline = None

    def process(batch):
        nonlocal baseline, new, reused
        existing = [_load(store, scope, scope_id, spec) for spec in batch]
        # Check all currently planned cached records before executing a new trial.
        for body in existing:
            if body is not None:
                observed = _evidence(body["baseline"], family, instrument_type)
                if baseline is not None and observed != baseline:
                    raise ValueError("Inconsistent frozen baseline evidence")
                baseline = observed
        for spec, cached in zip(batch, existing):
            if cached is not None:
                trials.append(cached)
                reused += 1
                continue
            if new >= max_new_trials:
                continue
            if baseline is None:
                baseline = _evidence(asdict(_evaluate(family, defaults, data, options)), family, instrument_type)
            candidate = _evidence(asdict(_evaluate(family, spec["parameters"], data, options)), family, instrument_type)
            identity = _record_id(scope_id, spec)
            body = {"scope": scope, "spec": spec, "trial_id": identity,
                    "baseline": asdict(baseline), "candidate": asdict(candidate),
                    "review": _review(baseline, candidate, min_oos_trades)}
            row = LearningRecord(identity, TOPIC, _json(body), _digest(body),
                datetime.now(timezone.utc).isoformat(), 0.0,
                "Adaptive retrospective parameter selection; not independent evidence.",
                ("research-only", contract_id, family))
            store.add_learnings_once([row])
            trials.append(_load(store, scope, scope_id, spec))
            new += 1

    process(specs)
    phase = "SEED_GENERATION"
    planned = list(specs)
    if len(trials) == len(specs):
        frontier = _frontier(trials)
        if frontier:
            parent = frontier[0]
            seen = {_json(defaults), *(_json(s["parameters"]) for s in specs)}
            children = [{"generation": 2, "parent_trial_id": parent["trial_id"], "parameters": p}
                        for p in _neighbors(family, parent["spec"]["parameters"]) if _json(p) not in seen]
            planned.extend(children)
            process(children)
            phase = "REFINEMENT_GENERATION"
        else:
            phase = "STOP_NO_ELIGIBLE_PARENT"
    frontier = _frontier(trials)
    return {"schema": SCHEMA, "campaign_id": scope_id, "scope": scope, "phase": phase,
            "status": "COMPLETE" if len(trials) == len(planned) else "PARTIAL",
            "new_trials": new, "reused_trials": reused, "planned_trials": len(planned),
            "results": trials, "pareto_trial_ids": [r["trial_id"] for r in frontier],
            "rejection_summary": {reason: sum(reason in t["review"]["reasons"] for t in trials)
                                  for reason in sorted({r for t in trials for r in t["review"]["reasons"]})},
            "independent_test_verified": False, "strategy_promotion_authorized": False,
            "paper_order_authorized": False, "live_trading_authorized": False,
            "broker_orders_transmitted": 0}
