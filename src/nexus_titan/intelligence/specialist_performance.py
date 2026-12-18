"""Matched, retrospective specialist evaluation; no execution or weight changes."""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from math import fsum
import json
import re

from .calibration import CalibrationObservation, ProbabilityCalibrator
from .specialist_roles import SPECIALIST_ROLES

_MAX_EVENTS = 10_000
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")


def _token(value, label):
    if type(value) is not str or not _TOKEN.fullmatch(value):
        raise ValueError(f"Invalid {label}")
    return value


def _stamp(value):
    if type(value) is not str or len(value) > 40:
        raise ValueError("Expected bounded ISO timestamp")
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.utcoffset() is None:
            raise ValueError("Timezone required")
        return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Invalid timezone-aware timestamp") from exc


def canonicalize_specialist_events(plan: dict) -> tuple[str, list[str], list[dict], str]:
    """Validate and canonicalize matched, nonoverlapping retrospective events."""
    if type(plan) is not dict or set(plan) != {"event_definition", "roles", "events"}:
        raise ValueError("Expected event_definition, roles and events")
    definition = _token(plan["event_definition"], "event definition")
    roles = plan["roles"]
    if (type(roles) is not list or not 2 <= len(roles) <= len(SPECIALIST_ROLES)
            or any(type(role) is not str or role not in SPECIALIST_ROLES for role in roles)
            or len(set(roles)) != len(roles)):
        raise ValueError("Expected distinct canonical specialist roles")
    roles = sorted(roles)
    events = plan["events"]
    if type(events) is not list or len(events) > _MAX_EVENTS:
        raise ValueError("Expected bounded event list")
    seen = set()
    canonical = []
    for item in events:
        if type(item) is not dict or set(item) != {"event_id", "regime", "predicted_at", "resolved_at", "outcome", "evidence_split", "probabilities"}:
            raise ValueError("Invalid event fields")
        event_id = _token(item["event_id"], "event ID")
        if event_id.casefold() in seen:
            raise ValueError("Duplicate event ID")
        seen.add(event_id.casefold())
        regime = _token(item["regime"], "regime")
        start, end = _stamp(item["predicted_at"]), _stamp(item["resolved_at"])
        if end <= start or type(item["outcome"]) is not bool or item["evidence_split"] != "OUT_OF_SAMPLE":
            raise ValueError("Expected resolved OUT_OF_SAMPLE binary event")
        forecasts = item["probabilities"]
        if type(forecasts) is not dict or set(forecasts) != set(roles):
            raise ValueError("Every event must match declared specialist roster")
        if any(type(p) not in (int, float) or not 0 <= p <= 1 for p in forecasts.values()):
            raise ValueError("Probability must be finite and within [0, 1]")
        canonical.append({"event_id": event_id, "regime": regime, "predicted_at": start.isoformat(),
                          "resolved_at": end.isoformat(), "outcome": item["outcome"],
                          "evidence_split": "OUT_OF_SAMPLE", "probabilities": {r: float(forecasts[r]) for r in roles}})
    canonical.sort(key=lambda x: (_stamp(x["predicted_at"]), x["event_id"]))
    for prev, current in zip(canonical, canonical[1:]):
        if _stamp(current["predicted_at"]) < _stamp(prev["resolved_at"]):
            raise ValueError("Overlapping event windows cannot count as independent observations")
    digest = sha256(json.dumps({"event_definition": definition, "roles": roles, "events": canonical},
                               sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    return definition, roles, canonical, digest


def score_specialist(rows, role):
    """Score a single lane on previously canonicalized events."""
    obs = [CalibrationObservation(row["event_id"], row["probabilities"][role], row["outcome"],
                                  _stamp(row["predicted_at"]), _stamp(row["resolved_at"])) for row in rows]
    report = ProbabilityCalibrator(min_samples=30).evaluate(obs)
    n = len(obs)
    brier = report.brier_score
    return {"samples": n, "brier_score": brier,
            "brier_gain_vs_neutral": None if brier is None else 0.25 - brier,
            "expected_calibration_error": report.expected_calibration_error,
            "mean_probability": fsum(o.probability for o in obs)/n if n else None,
            "observed_frequency": sum(o.outcome for o in obs)/n if n else None,
            "status": report.status}


def evaluate_specialist_performance(plan: dict) -> dict:
    """Compare matched binary forecasts; supplied OOS claims are not attestation."""
    definition, roles, canonical, digest = canonicalize_specialist_events(plan)
    groups = {}
    for item in canonical:
        groups.setdefault(item["regime"], []).append(item)
    reports = {role: {"overall": score_specialist(canonical, role),
                      "by_regime": {g: score_specialist(rows, role) for g, rows in sorted(groups.items())}} for role in roles}
    comparisons = []
    for i, a in enumerate(roles):
        for b in roles[i+1:]:
            diffs = [(row["probabilities"][b]-int(row["outcome"]))**2 -
                     (row["probabilities"][a]-int(row["outcome"]))**2 for row in canonical]
            comparisons.append({"role_a": a, "role_b": b, "samples": len(diffs),
                                "a_brier_advantage": fsum(diffs)/len(diffs) if diffs else None,
                                "a_better_events": sum(d > 0 for d in diffs),
                                "b_better_events": sum(d < 0 for d in diffs),
                                "ties": sum(d == 0 for d in diffs)})
    return {"schema": "titan.specialist-performance.v1", "event_definition": definition,
            "input_sha256": digest, "matched_events": len(canonical),
            "status": "READY_FOR_REVIEW" if len(canonical) >= 30 else "INSUFFICIENT_EVIDENCE",
            "role_reports": reports, "paired_comparisons": comparisons,
            "independent_source_verified": False, "weight_change_authorized": False,
            "strategy_promotion_authorized": False, "live_trading_authorized": False,
            "limitations": ["Caller-supplied retrospective probabilities and outcomes are not authenticated.",
                            "Non-overlap and sample count do not establish statistical independence.",
                            "Scores evaluate binary probabilities, not trade profitability or execution.",
                            "No agent weights, risk limits, or permissions are changed."]}
