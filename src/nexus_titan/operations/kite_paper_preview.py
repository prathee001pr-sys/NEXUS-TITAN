"""Read-only synthetic fill preview using existing cost and execution engines.

No order creation, approval, risk permit, portfolio mutation or broker access.
A future authorized lifecycle must go through SyntheticFOExecutionGateway.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from nexus_titan.data.kite_readonly import DepthQuote, MarketDataDenied, _aware, _positive
from nexus_titan.simulation.execution_simulator import ExecutionRequest, simulate_execution
from nexus_titan.cost.charges import IndianCostConfig, calculate_indian_trade_costs


@dataclass(frozen=True)
class FillPreview:
    status: str
    units: int
    remaining: int
    estimated_price: Decimal | None
    indicative_cost: Decimal
    quote_sha256: str
    master_sha256: str
    cost_schedule_version: str
    synthetic: bool = True
    paper_order_authorized: bool = False
    broker_orders_transmitted: int = 0


def preview_option_fill(quote: DepthQuote, *, side: str, units: int,
                        decision_time: datetime, review_time: datetime,
                        limit_price=None, slippage_bps=0, cost_config=IndianCostConfig()):
    if (type(quote) is not DepthQuote or quote.synthetic is not True or quote.contract.kind not in ("CE", "PE")
            or side not in ("BUY", "SELL") or type(units) is not int or not 0 < units <= 10**6
            or units % quote.contract.lot_size):
        raise MarketDataDenied("Only synthetic whole-lot option previews")
    start, now = _aware(decision_time), _aware(review_time)
    if not start < quote.source_time <= quote.received_time <= now or now-quote.source_time > timedelta(seconds=5):
        raise MarketDataDenied("Preview requires a subsequent fresh quote")
    if now.date() > quote.contract.expiry:
        raise MarketDataDenied("Expired contract")
    if type(slippage_bps) not in (int, float) or not 0 <= slippage_bps <= 100:
        raise MarketDataDenied("Invalid synthetic slippage")
    limit = None if limit_price is None else _positive(limit_price)
    tick = quote.contract.tick_size
    if limit is not None and limit % tick:
        raise MarketDataDenied("Off-tick limit")
    available = quote.ask_qty if side == "BUY" else quote.bid_qty
    available -= available % quote.contract.lot_size
    midpoint = (quote.ask + quote.bid) / 2
    spread = (quote.ask - quote.bid) / midpoint * 10000
    result = simulate_execution(ExecutionRequest(side, units, float(midpoint), available,
                                                 float(spread), slippage_bps))
    price, fee, fill, status = None, Decimal(0), result.filled_quantity, result.status
    if fill:
        # Quantize the exact executable touch plus slippage, not float-rounded reference.
        raw = (quote.ask if side == "BUY" else quote.bid) + midpoint*Decimal(str(slippage_bps))/10000*(1 if side == "BUY" else -1)
        price = (raw/tick).to_integral_value(rounding=ROUND_CEILING if side == "BUY" else ROUND_FLOOR)*tick
        if price <= 0 or (limit is not None and (price > limit if side == "BUY" else price < limit)):
            price, fill, status = None, 0, "UNFILLED"
        else:
            charge = calculate_indian_trade_costs(side, float(price), fill, "OPTIONS", cost_config)
            fee = Decimal(str(charge.total_charges))
    return FillPreview(status, fill, units-fill, price, fee, quote.payload_sha256, quote.master_sha256, cost_config.version)
