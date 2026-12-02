"""Stage 169: bounded exact closed-trade accounting sanity (offline only)."""
from dataclasses import dataclass
from decimal import Context, Decimal, InvalidOperation, localcontext
import re

_SIGNED = re.compile(r'-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,8})?\Z')
_COST = re.compile(r'(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,8})?\Z')
_MAX_TRADES = 5000

@dataclass(frozen=True)
class PerformanceReceipt:
    accepted: bool
    net_pnl: Decimal | None
    errors: tuple[str, ...]

def audit_closed_trades(gross_pnls: tuple[str, ...], costs: tuple[str, ...]) -> PerformanceReceipt:
    if (type(gross_pnls) is not tuple or type(costs) is not tuple
            or not 1 <= len(gross_pnls) <= _MAX_TRADES or len(gross_pnls) != len(costs)):
        return PerformanceReceipt(False, None, ('missing, oversized or mismatched trades',))
    if (any(type(x) is not str or not _SIGNED.fullmatch(x) for x in gross_pnls)
            or any(type(x) is not str or not _COST.fullmatch(x) for x in costs)):
        return PerformanceReceipt(False, None, ('invalid amounts',))
    try:
        gross = tuple(Decimal(x) for x in gross_pnls)
        charges = tuple(Decimal(x) for x in costs)
        # Exact for bounded inputs and counts; no dependence on caller context.
        with localcontext(Context(prec=40)):
            net = sum((g-c for g,c in zip(gross, charges)), Decimal('0'))
    except (InvalidOperation, ValueError, TypeError):
        return PerformanceReceipt(False, None, ('invalid amounts',))
    return PerformanceReceipt(True, net, ())
