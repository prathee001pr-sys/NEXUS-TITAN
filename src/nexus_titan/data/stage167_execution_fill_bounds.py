"""Stage 167: bounded synthetic fill-price sanity checks; not broker execution."""
from dataclasses import dataclass
import math
from fractions import Fraction

@dataclass(frozen=True)
class FillReceipt:
    accepted: bool
    errors: tuple[str, ...]

def audit_fill(*, side: str, reference_price: float, fill_price: float, max_adverse_bps: float) -> FillReceipt:
    values = (reference_price, fill_price, max_adverse_bps)
    try:
        valid = type(side) is str and side in ('BUY', 'SELL') and all(
            type(x) in (float, int) and math.isfinite(x) for x in values)
    except OverflowError:
        valid = False
    if not valid:
        return FillReceipt(False, ('invalid inputs',))
    if reference_price <= 0 or fill_price <= 0 or max_adverse_bps < 0:
        return FillReceipt(False, ('invalid price or bound',))
    # Compare decimal input values as exact ratios, avoiding float overflow
    # and rounding errors at the adverse-slippage policy boundary.
    reference, fill, bound = (Fraction(str(x)) for x in values)
    adverse = (fill - reference) if side == 'BUY' else (reference - fill)
    accepted = adverse * 10000 <= bound * reference
    return FillReceipt(accepted, () if accepted else ('adverse fill exceeds limit',))
