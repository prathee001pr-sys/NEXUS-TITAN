"""Explicit user-supplied cost rates, no exchange fee assumptions."""
from dataclasses import dataclass
from math import isfinite

@dataclass(frozen=True)
class PaperCosts:
    gross_notional: float
    brokerage: float
    statutory_and_exchange: float
    total_cost: float
    assumptions_verified: bool = False

def validate_paper_cost_schedule(*, brokerage_flat: float, fee_rate: float) -> None:
    """Validate assumed costs even when an order has no executed quantity."""
    if (type(brokerage_flat) not in (int, float) or not 0 <= brokerage_flat <= 1e12
            or type(fee_rate) not in (int, float) or not 0 <= fee_rate <= 1):
        raise ValueError('invalid cost inputs')


def estimate_paper_costs(*, quantity: int, price: float, brokerage_flat: float, fee_rate: float) -> PaperCosts:
    if type(quantity) is not int or not 1 <= quantity <= 1_000_000:
        raise ValueError('invalid quantity')
    validate_paper_cost_schedule(brokerage_flat=brokerage_flat, fee_rate=fee_rate)
    if type(price) not in (int, float) or not 1e-8 <= price <= 1e9:
        raise ValueError('invalid cost inputs')
    notional=quantity*price
    if not isfinite(notional): raise ValueError('notional overflow')
    fees=notional*fee_rate
    return PaperCosts(notional,brokerage_flat,fees,brokerage_flat+fees)
