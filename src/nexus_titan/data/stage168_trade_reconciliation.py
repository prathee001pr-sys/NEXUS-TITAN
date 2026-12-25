"""Stage 168: bounded exact synthetic order/fill quantity reconciliation; no broker calls."""
from dataclasses import dataclass
from decimal import Context, Decimal, InvalidOperation, localcontext
import re

_AMOUNT = re.compile(r'(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,8})?\Z')
_MAX_FILLS = 5000

@dataclass(frozen=True)
class ReconciliationReceipt:
    accepted: bool
    filled: Decimal | None
    errors: tuple[str, ...]

def reconcile_quantities(requested: str, fills: tuple[str, ...]) -> ReconciliationReceipt:
    if (type(requested) is not str or not _AMOUNT.fullmatch(requested)
            or type(fills) is not tuple or not 1 <= len(fills) <= _MAX_FILLS
            or any(type(v) is not str or not _AMOUNT.fullmatch(v) for v in fills)):
        return ReconciliationReceipt(False, None, ('invalid quantities',))
    try:
        q = Decimal(requested)
        amounts = tuple(Decimal(v) for v in fills)
        if q <= 0 or any(x <= 0 for x in amounts):
            raise ValueError('nonpositive quantity')
        # Up to 5000 bounded 26-digit values; 40 digits avoid rounding,
        # regardless of the ambient Decimal precision.
        with localcontext(Context(prec=40)):
            total = sum(amounts, Decimal('0'))
    except (InvalidOperation, ValueError, TypeError):
        return ReconciliationReceipt(False, None, ('invalid quantities',))
    if total > q:
        return ReconciliationReceipt(False, total, ('overfill',))
    if total < q:
        return ReconciliationReceipt(False, total, ('partial fill',))
    return ReconciliationReceipt(True, total, ())
