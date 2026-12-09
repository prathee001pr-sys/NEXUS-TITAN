"""Bounded, resumable F&O strategy discovery using the existing walk-forward engine.

All results are retrospective selection evidence. This module does not create
validated proposals, execute generated code, deploy policies or route orders.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re

from .engine import LearningRecord, LearningStore
from .experimentation import StrategyExperimentRunner, StrategyEvidence, _comparison_reasons, _valid_evidence
from nexus_titan.research.v6_strategies import AVAILABLE_STRATEGIES

SCHEMA = "titan.evolve.fo-research-campaign.v1"
TOPIC = "fo-research-campaign-trial"
# A fixed, outcome-independent order spanning different indicator families.
PRIORITY = ("ema", "rsi", "atr_channel", "macd", "bollinger", "rsi_momentum", "regime_adaptive", "sma")
IST = timezone(timedelta(hours=5, minutes=30))


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _number(value, low, high):
    if type(value) not in (float, int) or not low <= value <= high or not math.isfinite(value):
        raise ValueError("Invalid bounded research numeric input")
    return float(value)


def _normalize(candles):
    # Existing indicators can be quadratic; cap work before invoking the engine.
    if type(candles) not in (list, tuple) or not 100 <= len(candles) <= 2000:
        raise ValueError("Research campaign requires 100 to 2000 candles")
    result = []
    previous = None
    for row in candles:
        if type(row) is not dict or type(row.get("timestamp")) is not str:
            raise ValueError("Each candle requires an explicit timezone-aware timestamp")
        stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("Timezone-aware timestamps required")
        stamp = stamp.astimezone(IST)
        if previous is not None and stamp <= previous:
            raise ValueError("Campaign candles must be strictly chronological")
        values = {k: _number(row.get(k), 0 if k == "volume" else 1e-9, 1e12)
                  for k in ("open", "high", "low", "close", "volume")}
        if values["low"] > min(values["open"], values["close"], values["high"]) or values["high"] < max(values["open"], values["close"]):
            raise ValueError("Invalid candle OHLC bounds")
        result.append({"timestamp": stamp.isoformat(), **values})
        previous = stamp
    return result


def campaign_data_sha256(candles):
    """Canonical pin for precisely the candle fields used by the runner."""
    return _digest(_normalize(candles))


def _evaluator_fingerprint():
    # Bind core evaluator sources, not a claim of complete dependency attestation.
    root = Path(__file__).resolve().parent.parent
    paths = ("self_improvement/research_campaign.py", "self_improvement/experimentation.py",
             "research/v6_strategies.py", "research/v6_validation.py",
             "research/backtest.py", "research/indicators.py", "cost/charges.py",
             "risk/portfolio_risk.py", "risk/authoritative_risk.py")
    return _digest({p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in paths})


def _evidence(data, key, instrument_type):
    if type(data) is not dict:
        raise ValueError("Invalid campaign evidence")
    item = StrategyEvidence(**{**data, "fold_returns_pct": tuple(data["fold_returns_pct"])})
    if (not _valid_evidence(item) or item.strategy_key != key or item.instrument_type != instrument_type
            or item.cost_model != "INDIAN_STATUTORY"):
        raise ValueError("Invalid campaign evidence")
    return item


def _review(baseline, candidate, minimum):
    n = min(baseline.total_oos_trades, candidate.total_oos_trades)
    reasons = list(_comparison_reasons(baseline, candidate, n, minimum))
    if any(c < b for b, c in zip(baseline.fold_returns_pct, candidate.fold_returns_pct)):
        reasons.append("Candidate underperformed the baseline in at least one fold.")
    return {
        "status": "REJECTED_OR_INSUFFICIENT" if reasons else "FURTHER_RESEARCH_ONLY",
        "reasons": reasons, "minimum_trade_count": n,
        "return_gain_pct_points": round(candidate.compounded_oos_return_pct - baseline.compounded_oos_return_pct, 8),
    }


def _robust_shortlist(trials):
    """Rank eligible research candidates by their weakest paired fold first.

    Also expose a bounded evidence map of fold gains and drawdown differences.
    This is selection on reused data, not independent validation.
    """
    diagnostics = {}
    for key, body in sorted(trials.items()):
        base, candidate = body["baseline"], body["candidate"]
        gains = [round(c - b, 8) for b, c in zip(
            base["fold_returns_pct"], candidate["fold_returns_pct"])]
        diagnostics[key] = {
            "paired_fold_gain_pct_points": gains,
            "worst_fold_gain_pct_points": min(gains),
            "drawdown_change_pct_points": round(
                candidate["worst_fold_drawdown_pct"] - base["worst_fold_drawdown_pct"], 8),
            "return_gain_pct_points": body["review"]["return_gain_pct_points"],
            "eligible": body["review"]["status"] == "FURTHER_RESEARCH_ONLY",
        }
    ranked = sorted((key for key, row in diagnostics.items() if row["eligible"]),
                    key=lambda key: (-diagnostics[key]["worst_fold_gain_pct_points"],
                                     diagnostics[key]["drawdown_change_pct_points"],
                                     -diagnostics[key]["return_gain_pct_points"], key))
    return ranked, diagnostics


def _trial(store, identity, scope, key):
    item = store.get_learning(identity)
    if item is None:
        return None
    body = json.loads(item.content)
    if (item.topic != TOPIC or item.source != _digest(body) or body.get("schema") != SCHEMA
            or body.get("scope") != scope or body.get("candidate_key") != key
            or item.confidence != 0.0 or item.tags != ("research-only", scope["contract_id"], key)):
        raise ValueError("Campaign checkpoint integrity mismatch")
    base = _evidence(body["baseline"], scope["baseline_key"], scope["instrument_type"])
    candidate = _evidence(body["candidate"], key, scope["instrument_type"])
    if body.get("review") != _review(base, candidate, scope["min_oos_trades"]):
        raise ValueError("Campaign checkpoint review mismatch")
    return body


def run_research_campaign(store: LearningStore, candles, *, data_sha256: str,
                          contract_id: str, instrument_type: str, baseline_key: str,
                          instrument_lot_size: int, starting_capital: float,
                          stop_loss_pct: float, risk_per_trade_pct: float = 1.0,
                          fee_per_side: float = 20.0, slippage_per_side: float = 2.0,
                          min_oos_trades: int = 30, max_new_trials: int = 2):
    """Run at most four new built-in comparisons per call and resume from memory.

    Contract identity is an operator-supplied label, not validated exchange
    metadata. This is a single-contract, long-only OHLCV approximation; not
    chain replay, quote-level execution or independently unseen data.
    """
    if type(contract_id) is not str or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", contract_id):
        raise ValueError("A bounded contract ID is required")
    if instrument_type not in ("FUTURES", "OPTIONS") or type(baseline_key) is not str or baseline_key not in PRIORITY or baseline_key not in AVAILABLE_STRATEGIES:
        raise ValueError("Unsupported F&O research scope")
    if (type(instrument_lot_size) is not int or not 1 <= instrument_lot_size <= 100000
            or type(min_oos_trades) is not int or not 30 <= min_oos_trades <= 100000
            or type(max_new_trials) is not int or not 1 <= max_new_trials <= 4):
        raise ValueError("Invalid lot size, sample floor or trial budget")
    data = _normalize(candles)
    pin = _digest(data)
    if type(data_sha256) is not str or pin != data_sha256:
        raise ValueError("Campaign candle digest mismatch")
    options = {
        "starting_capital": _number(starting_capital, 1, 1e12),
        "stop_loss_pct": _number(stop_loss_pct, 0.01, 99.99),
        "risk_per_trade_pct": _number(risk_per_trade_pct, 0.01, 1.0),
        "fee_per_side": _number(fee_per_side, 0, 1e6),
        "slippage_per_side": _number(slippage_per_side, 0, 1e6),
        "instrument_lot_size": instrument_lot_size, "instrument_type": instrument_type,
        "sizing_mode": "capital_risk", "use_indian_statutory_costs": True,
    }
    keys = [k for k in PRIORITY if k != baseline_key and k in AVAILABLE_STRATEGIES]
    scope = {"schema": SCHEMA, "data_sha256": pin, "contract_id": contract_id,
             "baseline_key": baseline_key, "instrument_type": instrument_type,
             "min_oos_trades": min_oos_trades, "options": options,
             "candidate_order": keys, "evaluator_sha256": _evaluator_fingerprint()}
    campaign_id = _digest(scope)
    trials = {}
    for key in keys:
        identity = _digest([SCHEMA, campaign_id, key])
        cached = _trial(store, identity, scope, key)
        if cached is not None:
            trials[key] = cached
    reused = len(trials)
    frozen_baseline = None
    for body in trials.values():
        observed = _evidence(body["baseline"], baseline_key, instrument_type)
        if frozen_baseline is not None and observed != frozen_baseline:
            raise ValueError("Inconsistent campaign baseline evidence")
        frozen_baseline = observed
    new = 0
    runner = StrategyExperimentRunner(min_oos_trades=min_oos_trades)
    for key in keys:
        if key in trials or new >= max_new_trials:
            continue
        comparison = runner.compare(data, baseline_key, key, **options)
        baseline = _evidence(asdict(comparison.baseline), baseline_key, instrument_type)
        if frozen_baseline is not None and baseline != frozen_baseline:
            raise ValueError("Inconsistent campaign baseline evidence")
        frozen_baseline = baseline
        candidate = _evidence(asdict(comparison.candidate), key, instrument_type)
        body = {"schema": SCHEMA, "scope": scope, "candidate_key": key,
                "baseline": asdict(baseline), "candidate": asdict(candidate),
                "review": _review(baseline, candidate, min_oos_trades)}
        identity = _digest([SCHEMA, campaign_id, key])
        record = LearningRecord(identity, TOPIC, _json(body), _digest(body),
                                datetime.now(timezone.utc).isoformat(), 0.0,
                                "Retrospective strategy selection only; not independent evidence.",
                                ("research-only", contract_id, key))
        store.add_learnings_once([record])
        trials[key] = _trial(store, identity, scope, key)
        new += 1
    ranked, diagnostics = _robust_shortlist(trials)
    return {"schema": SCHEMA, "campaign_id": campaign_id, "scope": scope,
            "status": "COMPLETE" if len(trials) == len(keys) else "PARTIAL",
            "new_trials": new, "reused_trials": reused,
            "remaining_candidates": [k for k in keys if k not in trials],
            "results": [trials[k] for k in keys if k in trials],
            "research_shortlist": ranked,
            "shortlist_rule": "WORST_PAIRED_FOLD_THEN_DRAWDOWN_THEN_RETURN",
            "candidate_diagnostics": diagnostics,
            "independent_test_verified": False, "strategy_promotion_authorized": False,
            "paper_order_authorized": False, "live_trading_authorized": False,
            "broker_orders_transmitted": 0}
