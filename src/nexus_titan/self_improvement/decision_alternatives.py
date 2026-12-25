"""Bounded historical decision alternatives using the existing F&O backtester."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

from .engine import LearningRecord, LearningStore
from .decision_memory import _decision_review_record_lineage
from .research_campaign import _normalize, _digest, _json, _number, _evaluator_fingerprint
from nexus_titan.research.backtest import run_backtest


def review_decision_alternatives(store: LearningStore, candles, *, data_sha256: str,
                                 contract_id: str, instrument_type: str,
                                 decision_index: int, horizon_bars: int,
                                 starting_capital: float, instrument_lot_size: int,
                                 stop_loss_pct: float, fee_per_side: float = 20,
                                 slippage_per_side: float = 2, spread_bps: float = 0,
                                 initial_margin_pct: float = 20,
                                 dataset_class: str = "UNVERIFIED_RESEARCH_SAMPLE"):
    """Compare a fixed historical decision against abstention, not select a trade.

    Independent hypothetical accounts share identical costs and risk assumptions.
    One entry decision uses the preceding close and the next open; any remaining
    position is closed at the horizon's final close by the existing simulator.
    No actual market fill, causal inference or permission is implied.
    """
    data = _normalize(candles)
    if type(data_sha256) is not str or _digest(data) != data_sha256:
        raise ValueError("Decision review candle digest mismatch")
    if (type(contract_id) is not str or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", contract_id)
            or instrument_type not in ("FUTURES", "OPTIONS")
            or type(decision_index) is not int or not 0 <= decision_index < len(data)-1
            or type(horizon_bars) is not int or not 1 <= horizon_bars <= 100
            or decision_index + horizon_bars >= len(data)
            or type(instrument_lot_size) is not int or not 1 <= instrument_lot_size <= 100000):
        raise ValueError("Invalid bounded decision review scope")
    if dataset_class not in ("SYNTHETIC_SMOKE_FIXTURE", "UNVERIFIED_RESEARCH_SAMPLE", "LICENSED_EXCHANGE_HISTORY"):
        raise ValueError("Unsupported declared dataset class")
    options = {
        "starting_capital": _number(starting_capital, 1, 1e12),
        "instrument_lot_size": instrument_lot_size,
        "instrument_type": instrument_type,
        "stop_loss_pct": _number(stop_loss_pct, 0.01, 99.99),
        "fee_per_side": _number(fee_per_side, 0, 1e6),
        "slippage_per_side": _number(slippage_per_side, 0, 1e6),
        "spread_bps": _number(spread_bps, 0, 10000),
        "initial_margin_pct": _number(initial_margin_pct, 1, 100),
        "sizing_mode": "capital_risk", "risk_per_trade_pct": 1.0,
        "use_indian_statutory_costs": True, "instrument_symbol": contract_id,
    }
    segment = data[decision_index:decision_index+horizon_bars+1]
    scope = {
        "schema": "titan.evolve.fo-decision-alternatives.v2",
        "window_sha256": _digest(segment), "contract_id": contract_id, "horizon_bars": horizon_bars,
        "decision_timestamp": data[decision_index]["timestamp"],
        "horizon_end_timestamp": data[decision_index+horizon_bars]["timestamp"],
        "options": options, "evaluator_sha256": _evaluator_fingerprint(),
        "reviewer_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
    }
    identity = "fo-decision-review:" + _digest(scope)
    scenarios = [("ABSTAIN", 0), ("LONG", 1)]
    if instrument_type == "FUTURES":
        scenarios.append(("SHORT", -1))
    results = {}
    for name, action in scenarios:
        simulated = run_backtest(
            segment, signal=lambda index, _history: action if index == 0 else 0,
            allow_short=name == "SHORT", **options)
        results[name] = {
            "status": ("ABSTAINED" if action == 0 else
                       "SIMULATED_CLOSED_TRADE" if simulated.total_trades else "NO_SIMULATED_TRADE"),
            "net_pnl": simulated.net_profit, "fees": simulated.total_fees,
            "return_pct": simulated.return_percent, "max_drawdown_pct": simulated.max_drawdown_percent,
            "closed_trades": simulated.total_trades,
            "intrabar_stops": simulated.intrabar_stops_hit,
            "trade_log_sha256": _digest(simulated.trade_log),
            "risk_rejections": simulated.rejected_for_risk_count,
            "net_pnl_minus_abstention": simulated.net_profit - results.get("ABSTAIN", {}).get("net_pnl", 0),
        }
    body = {
        "scope": scope, "alternatives": results,
        "disposition": "RETROSPECTIVE_DIAGNOSTIC_ONLY",
        "independent_test_verified": False, "strategy_promotion_authorized": False,
        "paper_order_authorized": False, "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
        "limitations": "OHLCV approximation; operator-selected historical window; no quote liquidity or actual fills.",
    }
    record = LearningRecord(identity, "fo-decision-alternatives", _json(body), _digest(body),
                            datetime.now(timezone.utc).isoformat(), 0.0,
                            "Retrospective cost-adjusted alternatives; no independent evidence.",
                            ("research-only", contract_id))
    # Preserve each source attachment while counting the economic window once.
    attachment = {"review_id": identity, "review_sha256": record.source, "data_sha256": data_sha256,
                  "decision_index": decision_index, "declared_dataset_class": dataset_class,
                  "window_sha256": scope["window_sha256"]}
    source_id = "fo-decision-source:" + _digest(attachment)
    source = LearningRecord(source_id, "fo-decision-source", _json(attachment), _digest(attachment),
                            record.learned_at, 0.0, "Local input reference for a retrospective review.",
                            ("research-only", "source-reference"))
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        added = store._checkpoint_records(db, [record])
        source_added = store._checkpoint_records(db, [source])
    return {**body, "scope": {**scope, "data_sha256": data_sha256, "decision_index": decision_index},
            "record_id": identity, "source_id": source_id, "added": bool(added),
            "source_added": bool(source_added)}


def decision_source_lineage(store: LearningStore, source_id: str) -> dict:
    """Resolve an attachment and its immutable review in one local read transaction."""
    if type(source_id) is not str or not re.fullmatch(r"fo-decision-source:[0-9a-f]{64}", source_id):
        raise ValueError("A counterfactual source reference is required")

    def read(db, identity, topic):
        row = db.execute("SELECT * FROM learnings WHERE learning_id=?", (identity,)).fetchone()
        if row is None or row["topic"] != topic or row["confidence"] != 0 or len(row["content"]) > 64000:
            raise ValueError("Counterfactual research record unavailable")
        body = json.loads(row["content"])
        if type(body) is not dict or _json(body) != row["content"] or _digest(body) != row["source"]:
            raise ValueError("Counterfactual research record changed")
        tags = json.loads(row["tags_json"])
        if type(tags) is not list or any(type(tag) is not str for tag in tags):
            raise ValueError("Counterfactual research record tags invalid")
        record = LearningRecord(identity, topic, row["content"], row["source"], row["learned_at"],
                                row["confidence"], row["evidence"], tuple(tags))
        return body, record

    def sha(value):
        return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None

    try:
        with store._connect() as db:
            db.execute("BEGIN")
            attachment, source_record = read(db, source_id, "fo-decision-source")
            fields = {"review_id", "review_sha256", "data_sha256", "decision_index",
                      "declared_dataset_class", "window_sha256"}
            if (set(attachment) != fields
                    or source_record.tags != ("research-only", "source-reference")
                    or source_id != "fo-decision-source:" + _digest(attachment)
                    or not all(sha(attachment[k]) for k in ("review_sha256", "data_sha256", "window_sha256"))
                    or type(attachment["decision_index"]) is not int
                    or not 0 <= attachment["decision_index"] < 1999
                    or attachment["declared_dataset_class"] not in (
                        "SYNTHETIC_SMOKE_FIXTURE", "UNVERIFIED_RESEARCH_SAMPLE", "LICENSED_EXCHANGE_HISTORY")
                    or type(attachment["review_id"]) is not str
                    or not re.fullmatch(r"fo-decision-review:[0-9a-f]{64}", attachment["review_id"])):
                raise ValueError("Counterfactual source identity or metadata mismatch")
            identity = attachment["review_id"]
            review, review_record = read(db, identity, "fo-decision-alternatives")
            graph = _decision_review_record_lineage(review_record, identity)
            if (graph["receipt_schema"] != "titan.evolve.fo-decision-alternatives.v2"
                    or attachment["review_sha256"] != review_record.source
                    or attachment["window_sha256"] != review["scope"]["window_sha256"]
                    or attachment["decision_index"] + review["scope"]["horizon_bars"] >= 2000):
                raise ValueError("Counterfactual review lineage mismatch")
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError("Counterfactual research record malformed") from exc
    return {"source_id": source_id, "source": attachment, "record_id": identity, "review": review,
            "independent_evidence_count": 0, "human_review_required": True}
