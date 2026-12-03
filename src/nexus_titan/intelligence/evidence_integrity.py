"""Cryptographic integrity and freshness checks for specialist evidence payloads.

A valid digest proves that a payload matches the supplied bytes; it does not
prove that the source is truthful, licensed, independent, or exchange-authentic.
Those claims still require external verification.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
from typing import Any


def _bounded_identity(value: object) -> bool:
    return (type(value) is str and 1 <= len(value) <= 128
            and value.strip() == value and value.isprintable())


def _canonical_payload(payload: object) -> bytes:
    if type(payload) is not dict:
        raise TypeError("payload must be a dictionary")
    # Bound depth and total nodes before JSON encoding. Reject non-string keys
    # rather than silently converting keys to JSON strings.
    stack = [(payload, 0)]
    visited = 0
    text_budget = 0
    while stack:
        value, depth = stack.pop()
        visited += 1
        if visited > 10000 or depth > 32:
            raise ValueError("payload exceeds structural bounds")
        if type(value) is dict:
            if len(value) > 10000 or any(type(k) is not str or len(k) > 1024 for k in value):
                raise ValueError("invalid payload keys")
            text_budget += sum(len(k) for k in value)
            if len(stack) + len(value) + visited > 10000:
                raise ValueError("payload exceeds structural bounds")
            stack.extend((v, depth + 1) for v in value.values())
        elif type(value) in (list, tuple):
            if len(value) > 10000:
                raise ValueError("oversized payload sequence")
            if len(stack) + len(value) + visited > 10000:
                raise ValueError("payload exceeds structural bounds")
            stack.extend((v, depth + 1) for v in value)
        elif type(value) is str:
            text_budget += len(value)
            if len(value) > 65536:
                raise ValueError("oversized payload text")
        elif value is not None and type(value) not in (bool, int, float):
            raise TypeError("invalid payload value")
        elif type(value) is int and value.bit_length() > 256:
            raise ValueError("oversized payload integer")
        if text_budget > 1_000_000:
            raise ValueError("oversized aggregate payload text")
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(canonical) > 1_000_000:
        raise ValueError("oversized payload bytes")
    return canonical


@dataclass(frozen=True, slots=True)
class EvidenceEnvelope:
    evidence_id: str
    source_id: str
    payload: dict[str, Any]
    sha256: str
    observed_at: str

    @classmethod
    def build(cls, *, evidence_id: str, source_id: str,
              payload: dict[str, Any], observed_at: str) -> "EvidenceEnvelope":
        canonical = _canonical_payload(payload)
        return cls(evidence_id=evidence_id, source_id=source_id, payload=json.loads(canonical),
                   sha256=hashlib.sha256(canonical).hexdigest(), observed_at=observed_at)


def verify_evidence_envelope(envelope: EvidenceEnvelope, *, now: datetime | None = None,
                             max_age_seconds: int = 300) -> tuple[bool, tuple[str, ...]]:
    """Check identity fields, canonical digest and freshness; never authenticates source."""
    issues: list[str] = []
    if type(envelope) is not EvidenceEnvelope:
        return False, ("evidence_type_invalid",)
    if not _bounded_identity(envelope.evidence_id):
        issues.append("evidence_id_missing")
    if not _bounded_identity(envelope.source_id):
        issues.append("source_id_missing")
    if type(max_age_seconds) is not int or not 0 <= max_age_seconds <= 86400:
        raise ValueError("max_age_seconds must be a non-negative integer")
    try:
        if type(envelope.observed_at) is not str or not 1 <= len(envelope.observed_at) <= 64:
            raise ValueError
        observed = datetime.fromisoformat(envelope.observed_at.replace("Z", "+00:00"))
        if observed.tzinfo is None or observed.utcoffset() is None:
            raise ValueError
        current = datetime.now(timezone.utc) if now is None else now
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError
        age = (current.astimezone(timezone.utc) - observed.astimezone(timezone.utc)).total_seconds()
        if age < -30:
            issues.append("evidence_timestamp_in_future")
        elif age > max_age_seconds:
            issues.append("evidence_stale")
    except (ValueError, AttributeError, TypeError, OverflowError):
        issues.append("evidence_timestamp_invalid")
    try:
        canonical = _canonical_payload(envelope.payload)
        actual = hashlib.sha256(canonical).hexdigest()
        if (type(envelope.sha256) is not str or re.fullmatch(r"[0-9a-fA-F]{64}", envelope.sha256) is None
                or not hmac.compare_digest(actual, envelope.sha256.lower())):
            issues.append("evidence_digest_mismatch")
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
        issues.append("evidence_payload_not_canonicalizable")
    return not issues, tuple(issues)
