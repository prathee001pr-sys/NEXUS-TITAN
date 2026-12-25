"""Read-only graph projection of one archived F&O decision review.

Nodes are locally recorded claims, not attested datasets or executable policies.
No new persistence, model provider, graph database or promotion path is needed.
"""
from __future__ import annotations

from datetime import datetime
import json
import math
import re

from .engine import LearningRecord, LearningStore
from .research_campaign import _digest, _json


_SCHEMAS = ("titan.evolve.fo-decision-alternatives.v1", "titan.evolve.fo-decision-alternatives.v2")
_FLAGS = ("independent_test_verified", "strategy_promotion_authorized",
          "paper_order_authorized", "live_trading_authorized")


def _sha(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _valid_v2_alternatives(alternatives, options, horizon):
    """Validate internal score consistency, without claiming replay or authenticity."""
    capital = options["starting_capital"]
    if type(capital) not in (int, float) or not 1 <= capital <= 1e12:
        return False
    numeric = ("net_pnl", "fees", "return_pct", "max_drawdown_pct", "net_pnl_minus_abstention")
    counts = ("closed_trades", "intrabar_stops", "risk_rejections")
    fields = set(numeric + counts + ("status", "trade_log_sha256"))
    for name, result in alternatives.items():
        if type(result) is not dict or set(result) != fields:
            return False
        if any(type(result[k]) not in (int, float) or not math.isfinite(result[k]) for k in numeric):
            return False
        if any(type(result[k]) is not int or not 0 <= result[k] <= horizon for k in counts):
            return False
        if (result["fees"] < 0 or result["max_drawdown_pct"] < 0
                or result["closed_trades"] > 1 or result["intrabar_stops"] > result["closed_trades"]
                or not _sha(result["trade_log_sha256"])
                or not math.isclose(result["return_pct"], result["net_pnl"] / capital * 100,
                                    rel_tol=1e-9, abs_tol=1e-9)
                or result["net_pnl_minus_abstention"] != result["net_pnl"]):
            return False
        expected = ("ABSTAINED" if name == "ABSTAIN" else
                    "SIMULATED_CLOSED_TRADE" if result["closed_trades"] else "NO_SIMULATED_TRADE")
        if result["status"] != expected:
            return False
        if not result["closed_trades"] and (any(result[k] != 0 for k in numeric)
                                             or result["trade_log_sha256"] != _digest([])):
            return False
        if name == "ABSTAIN" and any(result[k] != 0 for k in counts):
            return False
    return True


def decision_review_lineage(store: LearningStore, learning_id: str) -> dict:
    """Verify local receipt integrity and show only its pinned relationships.

    This does not recompute simulated P&L, authenticate source data, or prove
    that an archived evaluator is the currently installed version.
    """
    prefix = "fo-decision-review:"
    if type(learning_id) is not str or not learning_id.startswith(prefix) or not _sha(learning_id[len(prefix):]):
        raise ValueError("Canonical decision review ID required")
    try:
        record = store.get_learning(learning_id)
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError("Decision review receipt integrity mismatch") from exc
    return _decision_review_record_lineage(record, learning_id)


def _decision_review_record_lineage(record: LearningRecord | None, learning_id: str) -> dict:
    """Validate the same receipt for standalone and transactional source reads."""
    prefix = "fo-decision-review:"
    if (record is None or record.topic != "fo-decision-alternatives"
            or record.confidence != 0.0 or len(record.content) > 65536):
        raise ValueError("Decision review receipt missing or invalid")
    try:
        body = json.loads(record.content)
        scope = body["scope"]
        contract = scope["contract_id"]
        version = scope["schema"]
        legacy = version == _SCHEMAS[0]
        data_key = "data_sha256" if legacy else "window_sha256"
        pins = [scope[k] for k in (data_key, "evaluator_sha256", "reviewer_sha256")]
        options = scope["options"]
        instrument = options["instrument_type"]
        start, end = (datetime.fromisoformat(scope[k]) for k in ("decision_timestamp", "horizon_end_timestamp"))
        names = {"ABSTAIN", "LONG", "SHORT"} if instrument == "FUTURES" else {"ABSTAIN", "LONG"}
        valid = (
            type(body) is dict and type(scope) is dict and type(options) is dict
            and version in _SCHEMAS
            and type(contract) is str and re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", contract) is not None
            and all(_sha(pin) for pin in pins)
            and instrument in ("FUTURES", "OPTIONS") and options["instrument_symbol"] == contract
            and options["use_indian_statutory_costs"] is True
            and type(scope["horizon_bars"]) is int and 1 <= scope["horizon_bars"] <= 100
            and ((legacy and type(scope["decision_index"]) is int
                  and 0 <= scope["decision_index"] < 1999
                  and scope["decision_index"] + scope["horizon_bars"] < 2000
                  and "window_sha256" not in scope)
                 or (not legacy and "decision_index" not in scope and "data_sha256" not in scope))
            and start.utcoffset() is not None and end.utcoffset() is not None and start < end
            and type(body["alternatives"]) is dict and set(body["alternatives"]) == names
            and (legacy or _valid_v2_alternatives(body["alternatives"], options, scope["horizon_bars"]))
            and body["disposition"] == "RETROSPECTIVE_DIAGNOSTIC_ONLY"
            and all(body.get(flag) is False for flag in _FLAGS)
            and type(body["broker_orders_transmitted"]) is int and body["broker_orders_transmitted"] == 0
            and record.tags == ("research-only", contract)
            and record.content == _json(body) and record.source == _digest(body)
            and learning_id == prefix + _digest(scope)
        )
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError("Decision review receipt integrity mismatch") from exc
    if not valid:
        raise ValueError("Decision review receipt integrity mismatch")
    nodes = [{"id": learning_id, "kind": "historical_decision_review"}]
    linked = (
        (("dataset:" + pins[0], "dataset_digest", "USES_RECORDED_DATASET") if legacy else
         ("window:" + pins[0], "window_digest", "USES_RECORDED_WINDOW")),
        ("contract:" + instrument + ":" + contract, "declared_contract", "REVIEWS_DECLARED_CONTRACT"),
        ("evaluator:" + pins[1], "evaluator_digest", "PINS_EVALUATOR"),
        ("reviewer:" + pins[2], "reviewer_digest", "PINS_REVIEWER"),
    )
    edges = []
    for identity, kind, relationship in linked:
        nodes.append({"id": identity, "kind": kind})
        edges.append({"from": learning_id, "to": identity, "relationship": relationship})
    return {
        "schema": "titan.evolve.decision-lineage.v1", "learning_id": learning_id,
        "local_receipt_integrity_checked": True, "nodes": nodes, "edges": edges,
        "receipt_schema": version, "source_attachment_needed_for_dataset": not legacy,
        "independent_evidence_count": 0,
        "decision_timestamp": scope["decision_timestamp"], "horizon_end_timestamp": scope["horizon_end_timestamp"],
        "alternative_names": sorted(names), "scores_recomputed": False,
        "dataset_authenticated": False, "evaluator_currently_installed_verified": False,
        **dict.fromkeys(_FLAGS, False), "broker_orders_transmitted": 0,
    }
