"""Conservative signal consensus; never substitutes for independent risk veto."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from itertools import islice
from typing import Iterable
import unicodedata

from .market_state import MarketState, has_usable_market_quality


class Decision(StrEnum):
    TRADE_CANDIDATE = "TRADE CANDIDATE"
    NO_TRADE = "NO TRADE"
    DATA_INVALID = "DATA INVALID"
    WAIT_FOR_CONFIRMATION = "WAIT FOR CONFIRMATION"


@dataclass(frozen=True, slots=True)
class SignalProposal:
    specialist_id: str
    action: str
    reason: str
    evidence_ref: str
    invalidation: str


@dataclass(frozen=True, slots=True)
class ConsensusResult:
    decision: Decision
    action: str | None
    supporting_roles: tuple[str, ...]
    opposing_roles: tuple[str, ...]
    reasons: tuple[str, ...]
    confidence_label: str = "UNCALIBRATED"


def _safe_text(value: object, cap: int) -> bool:
    return (type(value) is str and 0 < len(value) <= cap and bool(value.strip())
            and all(ch in "\n\t" or not unicodedata.category(ch).startswith("C")
                    for ch in value))


def _identity(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold()


def _safe_identity(value: object, cap: int) -> bool:
    return _safe_text(value, cap) and not any(ch in "\n\t" for ch in value)


class ConsensusEngine:
    """Requires valid state and independent role evidence; disagreement means wait."""

    VALID_ACTIONS = {"BUY", "SELL", "HOLD"}

    def evaluate(self, state: MarketState, proposals: Iterable[SignalProposal], *,
                 expected_roles: tuple[str, ...] | None = None) -> ConsensusResult:
        """Optionally require the complete roster fixed by the calling workflow.

        A roster is a completeness check, not proof of source independence or
        a mechanism for bypassing the existing consensus or risk requirements.
        """
        if not has_usable_market_quality(state):
            return ConsensusResult(Decision.DATA_INVALID, None, (), (),
                                   ("Market-state quality or freshness is invalid.",))
        roster = None
        if expected_roles is not None:
            if (type(expected_roles) is not tuple or not 2 <= len(expected_roles) <= 256
                    or any(not _safe_identity(role, 128) for role in expected_roles)):
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("Invalid expected specialist roster.",))
            roster = {_identity(role) for role in expected_roles}
            if len(roster) != len(expected_roles):
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("Duplicate identity in expected specialist roster.",))
        try:
            items = tuple(islice(proposals, 257))
        except Exception:
            return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                   ("Specialist evidence did not complete; confirmation is required.",))
        if len(items) > 256:
            return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                   ("Specialist proposal batch exceeds bounded review size.",))
        if not items:
            if roster is not None:
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("Expected specialist evidence is missing.",))
            return ConsensusResult(Decision.NO_TRADE, None, (), (), ("No specialist proposals supplied.",))
        seen_roles = set()
        directional_refs = set()
        for item in items:
            if (type(item) is not SignalProposal or type(item.action) is not str
                or item.action not in self.VALID_ACTIONS
                or not _safe_identity(item.specialist_id, 128)
                or not _safe_identity(item.evidence_ref, 1024)
                or not _safe_text(item.reason, 8192)
                or not _safe_text(item.invalidation, 8192)):
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("A proposal is incomplete or invalid; no signal inferred.",))
            role = _identity(item.specialist_id)
            if role in seen_roles:
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("Duplicate specialist identity; no independent confirmation inferred.",))
            seen_roles.add(role)
            if item.action in {"BUY", "SELL"}:
                ref=_identity(item.evidence_ref)
                if ref in directional_refs:
                    return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                           ("Repeated directional evidence reference; no independent confirmation inferred.",))
                directional_refs.add(ref)
        if roster is not None and seen_roles != roster:
            return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                   ("Specialist responses do not match the expected roster.",))
        directions = {item.action for item in items if item.action in {"BUY", "SELL"}}
        if not directions:
            return ConsensusResult(Decision.NO_TRADE, None, (), (), tuple(x.reason for x in items))
        if len(directions) > 1:
            return ConsensusResult(
                Decision.WAIT_FOR_CONFIRMATION, None,
                tuple(x.specialist_id for x in items if x.action == "BUY"),
                tuple(x.specialist_id for x in items if x.action == "SELL"),
                ("BUY and SELL specialists disagree; require more evidence.",),
            )
        action = next(iter(directions))
        supporters = tuple(x.specialist_id for x in items if x.action == action)
        holders = tuple(x.specialist_id for x in items if x.action == "HOLD")
        if len(supporters) < 2:
            return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, supporters, holders,
                                   ("Two distinct directional evidence sources are required.",))
        if holders:
            return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, supporters, holders,
                                   ("One or more specialists withheld confirmation.",))
        return ConsensusResult(Decision.TRADE_CANDIDATE, action, supporters, (),
                               tuple(x.reason for x in items))
