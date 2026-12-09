from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class PaperOrder:
    order_id: str
    quantity: int


@dataclass(frozen=True)
class PaperFill:
    fill_id: str
    order_id: str
    quantity: int
    price: float


@dataclass(frozen=True)
class ReconciliationReport:
    accepted: bool
    order_count: int
    fill_count: int
    total_filled_quantity: int
    reasons: tuple[str, ...]
    live_authorized: bool = False


def _valid_id(value):
    return (type(value) is str and 1 <= len(value) <= 128
            and value.strip() == value and value.isprintable())


def reconcile_shadow_orders(
    orders,
    fills,
) -> ReconciliationReport:
    if type(orders) not in (list, tuple):
        raise TypeError("Orders must be a sequence")

    if type(fills) not in (list, tuple):
        raise TypeError("Fills must be a sequence")

    if len(orders) > 100_000 or len(fills) > 100_000:
        raise ValueError("Shadow batch exceeds bounded evidence size")

    reasons = [] if orders else ["no_order_evidence"]
    order_map = {}
    filled = {}
    fill_ids = set()
    total_quantity = 0

    for order in orders:
        if not isinstance(order, PaperOrder):
            raise TypeError("PaperOrder required")

        if (
            not _valid_id(order.order_id)
            or type(order.quantity) is not int
            or not 1 <= order.quantity <= 1_000_000
        ):
            raise ValueError("Invalid order")

        if order.order_id in order_map:
            reasons.append("duplicate_order_id")

        order_map[order.order_id] = order
        filled.setdefault(order.order_id, 0)

    for fill in fills:
        if not isinstance(fill, PaperFill):
            raise TypeError("PaperFill required")

        if (
            not _valid_id(fill.fill_id)
            or not _valid_id(fill.order_id)
            or type(fill.quantity) is not int
            or not 1 <= fill.quantity <= 1_000_000
            or type(fill.price) not in (int, float)
            or not 1e-8 <= fill.price <= 1e9
            or not isfinite(fill.price)
        ):
            raise ValueError("Invalid fill")

        if fill.fill_id in fill_ids:
            reasons.append("duplicate_fill_id")
            continue

        fill_ids.add(fill.fill_id)

        if fill.order_id not in order_map:
            reasons.append("unknown_order_id")
            continue

        filled[fill.order_id] += fill.quantity
        total_quantity += fill.quantity

    for order_id, order in order_map.items():
        actual = filled[order_id]

        if actual > order.quantity:
            reasons.append("overfill")

        if actual < order.quantity:
            reasons.append("incomplete_fill")

    unique_reasons = tuple(dict.fromkeys(reasons))

    return ReconciliationReport(
        accepted=not unique_reasons,
        order_count=len(orders),
        fill_count=len(fills),
        total_filled_quantity=total_quantity,
        reasons=unique_reasons,
        live_authorized=False,
    )
