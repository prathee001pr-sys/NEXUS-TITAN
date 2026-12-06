"""Conservative signal consensus; never substitutes for independent risk veto."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from itertools import islice
from typing import Iterable

from .market_state import MarketState, StateQuality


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


class ConsensusEngine:
    """Requires valid state and independent role evidence; disagreement means wait."""

    VALID_ACTIONS = {"BUY", "SELL", "HOLD"}

    def evaluate(self, state: MarketState, proposals: Iterable[SignalProposal], *,
                 expected_roles: tuple[str, ...] | None = None) -> ConsensusResult:
        """Optionally require the complete roster fixed by the calling workflow.

        A roster is a completeness check, not proof of source independence or
        a mechanism for bypassing the existing consensus or risk requirements.
        """
        if (type(state) is not MarketState or type(state.quality) is not StateQuality
                or state.quality.valid is not True or state.quality.stale is not False
                or type(state.quality.missing_blocks) is not tuple or state.quality.missing_blocks
                or type(state.quality.warnings) is not tuple or state.quality.warnings):
            return ConsensusResult(Decision.DATA_INVALID, None, (), (),
                                   ("Market-state quality or freshness is invalid.",))
        roster = None
        if expected_roles is not None:
            if (type(expected_roles) is not tuple or not 2 <= len(expected_roles) <= 256
                    or any(type(role) is not str or not role.strip()
                           or len(role) > 128 or "\\x00" in role for role in expected_roles)):
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("Invalid expected specialist roster.",))
            roster = {role.strip().casefold() for role in expected_roles}
            if len(roster) != len(expected_roles):
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("Duplicate identity in expected specialist roster.",))
        try:
            items = tuple(islice(proposals, 257))
        except (OSError, RuntimeError, TypeError, ValueError):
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
                or any(type(value) is not str or not value.strip() or len(value) > cap
                       or "\x00" in value for value, cap in (
                           (item.specialist_id, 128), (item.reason, 8192),
                           (item.evidence_ref, 1024), (item.invalidation, 8192)))):
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("A proposal is incomplete or invalid; no signal inferred.",))
            role = item.specialist_id.strip().casefold()
            if role in seen_roles:
                return ConsensusResult(Decision.WAIT_FOR_CONFIRMATION, None, (), (),
                                       ("Duplicate specialist identity; no independent confirmation inferred.",))
            seen_roles.add(role)
            if item.action in {"BUY", "SELL"}:
                ref=item.evidence_ref.strip().casefold()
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
