"""Fail-closed reconciliation for synthetic execution events."""
from dataclasses import dataclass
from math import isfinite
from decimal import Context, Decimal, localcontext

@dataclass(frozen=True)
class PaperReconciliation:
    status: str
    total_filled: int
    remaining: int
    weighted_price: float | None
    reasons: tuple[str,...]

def reconcile_paper(*, order_quantity: int, events: tuple[tuple[str,int,float], ...]) -> PaperReconciliation:
    if type(order_quantity) is not int or not 1<=order_quantity<=1_000_000:
        raise ValueError('invalid order quantity')
    if type(events) is not tuple or len(events)>5000:
        raise ValueError('bounded immutable fill events required')
    seen=set(); total=0
    with localcontext(Context(prec=40)):
        value=Decimal(0)
        for event in events:
            if type(event) is not tuple or len(event)!=3: raise ValueError('invalid event')
            key,qty,price=event
            if (type(key) is not str or not key.strip() or len(key)>128
                    or key.strip()!=key or key in seen or type(qty) is not int
                    or not 1<=qty<=order_quantity or type(price) not in (int,float)
                    or not 1e-8<=price<=1e9 or not isfinite(price)):
                raise ValueError('duplicate or invalid fill')
            seen.add(key); total+=qty
            if total>order_quantity: raise ValueError('overfill or overflow')
            value+=qty*Decimal(str(price))
        average=float(value/total) if total else None
    status='FILLED' if total==order_quantity else 'PARTIAL' if total else 'UNFILLED'
    return PaperReconciliation(status,total,order_quantity-total,average,('SIMULATED_EVENTS_ONLY',))
