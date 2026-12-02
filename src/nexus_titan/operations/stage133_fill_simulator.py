"""Deterministic, bounded, research-only limit order fill simulator."""
from dataclasses import dataclass
from math import isfinite

@dataclass(frozen=True)
class PaperFill:
    status: str
    filled: int
    remaining: int
    average_price: float | None
    reason: str
    live_enabled: bool = False

def simulate_limit(*, side: str, quantity: int, limit_price: float, bid: float, ask: float, bid_size: int, ask_size: int, slippage: float = 0.0) -> PaperFill:
    if (type(side) is not str or side not in ('BUY','SELL') or type(quantity) is not int
            or not 1 <= quantity <= 1_000_000 or type(bid_size) is not int or type(ask_size) is not int
            or not 0 <= bid_size <= 1_000_000 or not 0 <= ask_size <= 1_000_000):
        raise ValueError('invalid order or quote size')
    if (any(type(v) not in (int,float) or not 0 <= v <= 1e9 or not isfinite(v)
            for v in (limit_price,bid,ask,slippage)) or min(limit_price,bid,ask) < 1e-8 or bid > ask):
        raise ValueError('invalid quote or price')
    price = ask + slippage if side == 'BUY' else bid - slippage
    if not 1e-8 <= price <= 1e9:
        raise ValueError('invalid adjusted price')
    crosses = price <= limit_price if side == 'BUY' else price >= limit_price
    available = ask_size if side == 'BUY' else bid_size
    filled = min(quantity,available) if crosses else 0
    status = 'FILLED' if filled == quantity else 'PARTIAL' if filled else 'UNFILLED'
    return PaperFill(status,filled,quantity-filled,price if filled else None,'SIMULATED_ONLY')
