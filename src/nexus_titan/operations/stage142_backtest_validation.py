from dataclasses import dataclass
from math import isfinite
from decimal import Context, Decimal, localcontext


@dataclass(frozen=True)
class BacktestExecution:
    gross_pnl: float
    brokerage: float
    taxes_fees: float
    spread_cost: float
    slippage_cost: float
    reported_net_pnl: float


@dataclass(frozen=True)
class BacktestValidation:
    accepted: bool
    calculated_net_pnl: float
    total_costs: float
    reasons: tuple[str, ...]
    live_authorized: bool = False


def validate_backtest_execution(
    execution: BacktestExecution,
    *,
    tolerance: float = 0.01,
) -> BacktestValidation:
    if not isinstance(execution, BacktestExecution):
        raise TypeError("BacktestExecution required")

    if (
        type(tolerance) not in (int, float)
        or not 0 <= tolerance <= 0.01
        or not isfinite(tolerance)
    ):
        raise ValueError("Invalid tolerance")

    fields = (
        execution.gross_pnl,
        execution.brokerage,
        execution.taxes_fees,
        execution.spread_cost,
        execution.slippage_cost,
        execution.reported_net_pnl,
    )

    if any(
        type(value) not in (int, float)
        or not -1e12 <= value <= 1e12
        or not isfinite(value)
        for value in fields
    ):
        raise ValueError("Invalid financial value")

    if any(value < 0 for value in fields[1:5]):
        raise ValueError("Negative execution cost")

    # Use the supplied decimal representations rather than cancellation-prone
    # binary float subtraction; isolate this audit from the caller's context.
    with localcontext(Context(prec=80)):
        gross, brokerage, taxes, spread, slippage, reported = (
            Decimal(str(value)) for value in fields
        )
        costs = brokerage + taxes + spread + slippage
        net = gross - costs
        mismatch = abs(net - reported) > Decimal(str(tolerance))
    reasons = []
    if mismatch:
        reasons.append("net_pnl_mismatch")

    if costs == 0:
        reasons.append("zero_execution_costs_require_review")

    return BacktestValidation(
        accepted=not reasons,
        calculated_net_pnl=float(net),
        total_costs=float(costs),
        reasons=tuple(reasons),
        live_authorized=False,
    )
