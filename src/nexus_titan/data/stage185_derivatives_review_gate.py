"""Stage 185: conservative independent research-only F&O review aggregator.

It NEVER grants broker access, order submission, live trading, capital use,
strategy promotion, or autonomous execution, even when all evidence is green.
"""
from __future__ import annotations
from dataclasses import dataclass
import re
from decimal import Decimal
from .stage180_paper_evidence_gate import PaperEvidenceReceipt
from .stage181_order_lifecycle import OrderLifecycleReceipt
from .stage182_option_legs import OptionLegReceipt
from .stage183_option_stress import OptionStressReceipt
from .stage184_oos_stability import OOSStabilityReceipt


@dataclass(frozen=True, slots=True)
class DerivativesReviewReceipt:
    accepted_for_offline_paper_review: bool
    blockers: tuple[str, ...]
    live_trading_authorized: bool = False
    autonomous_execution_authorized: bool = False
    strategy_promotion_authorized: bool = False


def _clean(receipt: object, cls: type) -> bool:
    return type(receipt) is cls and type(receipt.blockers) is tuple and not receipt.blockers


def _sha(value: object) -> bool:
    return type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _count(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def evaluate_derivatives_review(*, prior: PaperEvidenceReceipt,
                                lifecycle: OrderLifecycleReceipt,
                                legs: OptionLegReceipt,
                                stress: OptionStressReceipt,
                                oos: OOSStabilityReceipt,
                                contract_metadata_independently_verified: bool,
                                dataset_sha256: str,
                                dataset_provenance_independently_verified: bool,
                                live_requested: bool = False,
                                promotion_requested: bool = False,
                                autonomous_requested: bool = False) -> DerivativesReviewReceipt:
    checks = {
        'prior paper evidence': _clean(prior, PaperEvidenceReceipt) and prior.accepted_for_offline_paper_review is True and not prior.blockers and prior.live_trading_authorized is False and prior.strategy_promotion_authorized is False,
        'completed synthetic order': _clean(lifecycle, OrderLifecycleReceipt) and lifecycle.accepted is True and not lifecycle.blockers and lifecycle.final_state == 'FILLED' and type(lifecycle.filled_quantity) is Decimal and lifecycle.filled_quantity.is_finite() and 0 < lifecycle.filled_quantity < Decimal('1e18'),
        'F&O leg consistency': _clean(legs, OptionLegReceipt) and legs.accepted is True and not legs.blockers and _count(legs.leg_count, 1, 8) and _sha(legs.legs_sha256),
        'scenario stress': _clean(stress, OptionStressReceipt) and stress.accepted is True and not stress.blockers and _count(stress.scenario_count, 1, 64) and _clean(legs, OptionLegReceipt) and stress.legs_sha256 == legs.legs_sha256 and _sha(stress.legs_sha256),
        'walk-forward OOS evidence': _clean(oos, OOSStabilityReceipt) and oos.accepted is True and not oos.blockers and _count(oos.checked_folds, 2, 64) and _count(oos.positive_fold_ratio_bps, 0, 10000) and isinstance(dataset_sha256, str) and bool(re.fullmatch(r'[0-9a-f]{64}', dataset_sha256)) and oos.dataset_sha256 == dataset_sha256,
        'independently verified contract metadata': contract_metadata_independently_verified is True,
        'independently verified dataset provenance': dataset_provenance_independently_verified is True,
        'live trading prohibited': live_requested is False,
        'promotion prohibited': promotion_requested is False,
        'autonomous execution prohibited': autonomous_requested is False,
    }
    blockers = tuple(k for k, v in checks.items() if not v)
    return DerivativesReviewReceipt(not blockers, blockers, False, False, False)
