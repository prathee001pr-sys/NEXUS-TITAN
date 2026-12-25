"""Stage 180: fail-closed aggregate audit for offline PAPER-RESEARCH review only.

A green receipt CANNOT authorize live orders, autonomous trading, risk override,
capital deployment, model promotion, or broker connectivity.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import re

from .stage175_offline_review_gate import OfflineReviewReceipt
from .stage176_quote_sanity import QuoteReceipt
from .stage177_liquidity_participation import LiquidityReceipt
from .stage178_portfolio_risk_budget import PortfolioRiskReceipt
from .stage179_closed_trade_scorecard import ScorecardReceipt

_DIGEST = re.compile(r'[0-9a-f]{64}\Z')


@dataclass(frozen=True, slots=True)
class PaperEvidenceReceipt:
    accepted_for_offline_paper_review: bool
    blockers: tuple[str, ...]
    live_trading_authorized: bool = False
    strategy_promotion_authorized: bool = False


def evaluate_paper_evidence(
    *, prior: OfflineReviewReceipt, quote: QuoteReceipt,
    liquidity: LiquidityReceipt, risk: PortfolioRiskReceipt,
    scorecard: ScorecardReceipt,
    dataset_sha256: str, verified_snapshot_sha256: str,
    cost_assumptions_verified: bool, real_fill_claimed: bool = False,
    live_requested: bool = False, promotion_requested: bool = False,
) -> PaperEvidenceReceipt:
    """Screen supplied read-only receipts; structural checks do not authenticate them."""
    def clean(receipt, kind):
        return (type(receipt) is kind and receipt.accepted is True
                and type(receipt.blockers) is tuple and not receipt.blockers)

    def finite(value):
        return type(value) is Decimal and value.is_finite()

    def bps(value, *, positive=False):
        return (finite(value) and (value > 0 if positive else value >= 0)
                and value <= 10000)

    checks = {
        'prior offline review': isinstance(prior, OfflineReviewReceipt) and prior.accepted_for_offline_review is True and not prior.blockers and prior.live_trading_authorized is False,
        'quote sanity': clean(quote, QuoteReceipt) and finite(quote.midpoint)
            and 0 < quote.midpoint < Decimal('1e18') and bps(quote.spread_bps),
        'liquidity': clean(liquidity, LiquidityReceipt) and bps(liquidity.participation_bps, positive=True),
        'portfolio risk': clean(risk, PortfolioRiskReceipt) and bps(risk.risk_bps, positive=True),
        'closed trade scorecard': clean(scorecard, ScorecardReceipt)
            and finite(scorecard.net_pnl) and finite(scorecard.expectancy)
            and bps(scorecard.max_drawdown_bps)
            and (scorecard.profit_factor is None or
                 (finite(scorecard.profit_factor) and scorecard.profit_factor >= 0))
            and (scorecard.profit_factor is not None or scorecard.net_pnl >= 0)
            and ((scorecard.net_pnl == 0 and scorecard.expectancy == 0)
                 or (scorecard.net_pnl > 0 and 0 < scorecard.expectancy <= scorecard.net_pnl)
                 or (scorecard.net_pnl < 0 and scorecard.net_pnl <= scorecard.expectancy < 0)),
        'verified dataset digest': (
            isinstance(dataset_sha256, str) and bool(_DIGEST.fullmatch(dataset_sha256))
            and isinstance(verified_snapshot_sha256, str) and bool(_DIGEST.fullmatch(verified_snapshot_sha256))
            and dataset_sha256 == verified_snapshot_sha256
        ),
        'calibrated cost assumptions': cost_assumptions_verified is True,
        'no real fill claim': real_fill_claimed is False,
        'live trading prohibited': live_requested is False,
        'promotion prohibited': promotion_requested is False,
    }
    blockers = tuple(name for name, success in checks.items() if not success)
    return PaperEvidenceReceipt(not blockers, blockers, False, False)
