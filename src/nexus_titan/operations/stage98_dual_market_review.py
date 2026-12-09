"""Stage98: read-only combined assurance, never combined capital authority."""
from __future__ import annotations
from dataclasses import asdict,dataclass
import re
from .stage96_accounting_review import FOAccountingReview, FOAccountingBlocked, _exact_int
from .stage97_crypto_paper import CryptoPaperBook, CryptoPaperBlocked


class DualMarketBlocked(ValueError):
    pass


@dataclass(frozen=True,slots=True)
class DualMarketReview:
    indian: dict
    crypto: dict
    combined_pnl_cents: None = None
    combined_cash_cents: None = None
    cross_currency_conversion_verified: bool = False
    live_trading_enabled: bool = False
    real_market_shadow_validated: bool = False
    verdict: str = 'SYNTHETIC_DUAL_MARKET_REVIEW_ONLY_NO_LIVE'


def _validate_indian_review(indian: FOAccountingReview) -> None:
    """Check supplied projection economics, not independent journal authenticity."""
    if (type(indian) is not FOAccountingReview or indian.market != 'INDIAN_FO'
            or indian.currency != 'INR' or indian.live_trading_enabled is not False
            or indian.market_evidence_verified is not False
            or type(indian.broker_orders_transmitted) is not int
            or indian.broker_orders_transmitted != 0):
        raise DualMarketBlocked('Invalid Indian review authority boundary')
    if (type(indian.account_id) is not str or not 1 <= len(indian.account_id) <= 128
            or indian.account_id.strip() != indian.account_id or not indian.account_id.isprintable()
            or type(indian.journal_sha256) is not str
            or re.fullmatch(r'[0-9a-f]{64}', indian.journal_sha256) is None):
        raise DualMarketBlocked('Invalid Indian review account or journal identity')
    try:
        for name in ('journal_revision', 'initial_cents', 'cash_cents',
                     'remaining_cost_basis_cents', 'total_paid_execution_fees_cents',
                     'position_count', 'closed_position_count'):
            _exact_int(getattr(indian, name), nonnegative=True)
        for name in ('realized_gross_pnl_cents', 'realized_net_pnl_cents'):
            _exact_int(getattr(indian, name))
        for name in ('unrealized_net_pnl_cents', 'synthetic_equity_cents', 'net_pnl_cents'):
            value = getattr(indian, name)
            if value is not None:
                _exact_int(value)
    except FOAccountingBlocked as exc:
        raise DualMarketBlocked('Invalid bounded integer-cent Indian review') from exc
    realized_fees = indian.realized_gross_pnl_cents - indian.realized_net_pnl_cents
    if (indian.initial_cents <= 0
            or not 0 <= realized_fees <= indian.total_paid_execution_fees_cents
            or indian.cash_cents + indian.remaining_cost_basis_cents
               != indian.initial_cents + indian.realized_net_pnl_cents
            or bool(indian.position_count) != bool(indian.remaining_cost_basis_cents)):
        raise DualMarketBlocked('Indian cash, cost basis or fee conservation failed')
    if indian.unrealized_net_pnl_cents is None:
        if (indian.position_count == 0 or indian.synthetic_equity_cents is not None
                or indian.net_pnl_cents is not None):
            raise DualMarketBlocked('Incomplete or inconsistent Indian valuation')
    elif ((indian.position_count == 0 and indian.unrealized_net_pnl_cents != 0)
          or indian.net_pnl_cents != indian.realized_net_pnl_cents + indian.unrealized_net_pnl_cents
          or indian.synthetic_equity_cents != indian.initial_cents + indian.net_pnl_cents):
        raise DualMarketBlocked('Indian synthetic equity or net P&L does not reconcile')
    if any(value is not None for value in (indian.profit_factor, indian.expectancy_cents,
                                           indian.max_drawdown_percent)):
        raise DualMarketBlocked('Unsupported performance statistics in Indian review')


def read_only_dual_market_review(indian: FOAccountingReview, crypto: CryptoPaperBook) -> DualMarketReview:
    """Validate supplied Indian economics and replay Crypto; never net INR with USDT.

    A consistent caller-supplied Indian review is not independently authenticated.
    This read-only projection cannot allocate capital or authorize execution.
    """
    if not isinstance(crypto, CryptoPaperBook):
        raise DualMarketBlocked('Actual selected crypto book required')
    _validate_indian_review(indian)
    if indian.account_id == crypto.account_id:
        raise DualMarketBlocked('Independent account identities required')
    c = crypto.snapshot()  # replay checked, no exchanges / no broker network
    if (c.market != 'CRYPTO_PAPER' or c.currency != 'USDT' or c.live_trading_enabled is not False
            or type(c.exchange_orders_transmitted) is not int or c.exchange_orders_transmitted != 0
            or c.real_market_evidence_verified is not False
            or c.cash_cents + c.remaining_cost_basis_cents != c.initial_cents + c.realized_net_pnl_cents):
        raise DualMarketBlocked('Crypto provenance or accounting failed')
    if type(c.journal_tip) is not str or re.fullmatch(r'[0-9a-f]{64}', c.journal_tip) is None:
        raise DualMarketBlocked('Checked crypto journal head required')
    return DualMarketReview(asdict(indian), asdict(c))
