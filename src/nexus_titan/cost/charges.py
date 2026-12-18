"""Configurable Indian statutory transaction cost engine for equities and derivatives."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Literal

InstrumentType = Literal[
    "EQUITY_DELIVERY",
    "EQUITY_INTRADAY",
    "FUTURES",
    "OPTIONS",
]


@dataclass(frozen=True)
class TradeCostBreakdown:
    """Detailed statutory and broker charge breakdown for Indian markets."""
    brokerage: float
    stt: float
    exchange_charges: float
    sebi_charges: float
    stamp_duty: float
    gst: float
    total_charges: float
    schedule_version: str = "2026-2027.1"
    disclaimer: str = ("Indicative NSE schedule dated 2026-04-01; broker-specific charges and option exercise/physical-settlement "
                       "tax treatment may differ and are not fully modeled. Re-verify official charges before each release.")

    def summary_dict(self) -> dict[str, float | str]:
        return {
            "brokerage": self.brokerage,
            "stt": self.stt,
            "exchange_charges": self.exchange_charges,
            "sebi_charges": self.sebi_charges,
            "stamp_duty": self.stamp_duty,
            "gst": self.gst,
            "total_charges": self.total_charges,
            "schedule_version": self.schedule_version,
            "disclaimer": self.disclaimer,
        }


@dataclass(frozen=True)
class IndianCostConfig:
    """Standard Indian regulatory charge schedule (NSE / SEBI) matching Blueprint P0-08."""
    version: str = "2026-2027.1"
    effective_date: str = "2026-04-01"
    brokerage_pct: float = 0.03
    brokerage_flat_cap: float = 20.0
    gst_pct: float = 18.0
    sebi_per_crore: float = 10.0
    stt_equity_delivery_pct: float = 0.1
    stt_equity_intraday_sell_pct: float = 0.025
    stt_futures_sell_pct: float = 0.05
    stt_options_sell_pct: float = 0.15
    stt_options_exercise_pct: float = 0.15
    exchange_turnover_equity_pct: float = 0.00307
    exchange_turnover_futures_pct: float = 0.00183
    exchange_turnover_options_pct: float = 0.03553
    stamp_duty_equity_delivery_pct: float = 0.015
    stamp_duty_equity_intraday_pct: float = 0.003
    stamp_duty_futures_pct: float = 0.002
    stamp_duty_options_pct: float = 0.003
    option_brokerage_flat: float | None = None


def validate_indian_cost_config(config: IndianCostConfig) -> None:
    """Validate the indicative schedule even when a scenario produces no fills."""
    if type(config) is not IndianCostConfig:
        raise ValueError("Typed indicative cost configuration required.")
    flat = config.option_brokerage_flat
    if flat is not None and (type(flat) not in (int, float) or not 0 <= flat <= 10**6):
        raise ValueError("Invalid flat option brokerage.")
    config_numbers = (config.brokerage_pct, config.brokerage_flat_cap, config.gst_pct,
                      config.sebi_per_crore, config.stt_equity_delivery_pct,
                      config.stt_equity_intraday_sell_pct, config.stt_futures_sell_pct,
                      config.stt_options_sell_pct, config.stt_options_exercise_pct,
                      config.exchange_turnover_equity_pct, config.exchange_turnover_futures_pct,
                      config.exchange_turnover_options_pct, config.stamp_duty_equity_delivery_pct,
                      config.stamp_duty_equity_intraday_pct, config.stamp_duty_futures_pct,
                      config.stamp_duty_options_pct)
    if any(type(v) not in (int, float) or not 0 <= v <= 1e9 or not math.isfinite(v)
           for v in config_numbers):
        raise ValueError("Cost configuration must contain bounded finite non-negative rates and caps.")
    percentages = (config.brokerage_pct, config.gst_pct, *config_numbers[4:])
    if any(v > 100 for v in percentages) or config.sebi_per_crore > 10_000_000:
        raise ValueError("Indicative percentage or per-crore rate exceeds numerical bounds.")
    if (config.brokerage_flat_cap <= 0 or type(config.version) is not str
            or not config.version.strip() or len(config.version) > 80
            or type(config.effective_date) is not str or len(config.effective_date) != 10):
        raise ValueError("Cost schedule version/date and positive brokerage cap are required.")
    try:
        if date.fromisoformat(config.effective_date).isoformat() != config.effective_date:
            raise ValueError("Noncanonical date")
    except ValueError as exc:
        raise ValueError("Cost schedule effective date must be ISO YYYY-MM-DD.") from exc


def calculate_indian_trade_costs(
    side: Literal["BUY", "SELL"],
    price: float,
    quantity: int,
    instrument: InstrumentType = "EQUITY_DELIVERY",
    config: IndianCostConfig = IndianCostConfig(),
) -> TradeCostBreakdown:
    """Calculate indicative India charges using the configured exchange schedule.

    This helper does not fully model option exercise/physical settlement; it is
    an entry/exit estimate, not an official contract-note calculator.
    """
    if (isinstance(price, bool) or not isinstance(price, (int, float))
            or isinstance(quantity, bool) or not isinstance(quantity, int)):
        raise ValueError("Price must be numeric and quantity must be a whole integer.")
    if not (0 < price <= 1e9 and 1 <= quantity <= 10**9 and math.isfinite(price)
            and price * quantity <= 1e15):
        raise ValueError("Price, quantity and turnover must be finite and within research bounds.")
    if not isinstance(side, str) or side.upper() not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL.")
    if instrument not in ("EQUITY_DELIVERY", "EQUITY_INTRADAY", "FUTURES", "OPTIONS"):
        raise ValueError("Unsupported instrument type.")
    validate_indian_cost_config(config)
    turnover = price * quantity
    is_buy = side.upper() == "BUY"
    raw_brokerage = turnover * (config.brokerage_pct / 100.0)
    brokerage = min(raw_brokerage, config.brokerage_flat_cap)
    if instrument == "OPTIONS" and config.option_brokerage_flat is not None:
        brokerage = config.option_brokerage_flat

    stt = 0.0
    if instrument == "EQUITY_DELIVERY":
        stt = turnover * (config.stt_equity_delivery_pct / 100.0)
    elif instrument == "EQUITY_INTRADAY" and not is_buy:
        stt = turnover * (config.stt_equity_intraday_sell_pct / 100.0)
    elif instrument == "FUTURES" and not is_buy:
        stt = turnover * (config.stt_futures_sell_pct / 100.0)
    elif instrument == "OPTIONS" and not is_buy:
        stt = turnover * (config.stt_options_sell_pct / 100.0)

    if instrument in ("EQUITY_DELIVERY", "EQUITY_INTRADAY"):
        exchange_charges = turnover * (config.exchange_turnover_equity_pct / 100.0)
    elif instrument == "FUTURES":
        exchange_charges = turnover * (config.exchange_turnover_futures_pct / 100.0)
    else:
        exchange_charges = turnover * (config.exchange_turnover_options_pct / 100.0)

    sebi_charges = turnover * (config.sebi_per_crore / 10_000_000.0)
    stamp_duty = 0.0
    if is_buy:
        if instrument == "EQUITY_DELIVERY":
            stamp_duty = turnover * (config.stamp_duty_equity_delivery_pct / 100.0)
        elif instrument == "EQUITY_INTRADAY":
            stamp_duty = turnover * (config.stamp_duty_equity_intraday_pct / 100.0)
        elif instrument == "FUTURES":
            stamp_duty = turnover * (config.stamp_duty_futures_pct / 100.0)
        elif instrument == "OPTIONS":
            stamp_duty = turnover * (config.stamp_duty_options_pct / 100.0)

    taxable_service = brokerage + exchange_charges + sebi_charges
    gst = taxable_service * (config.gst_pct / 100.0)
    rounded_components = (round(brokerage, 2), round(stt, 2),
                          round(exchange_charges, 2), round(sebi_charges, 2),
                          round(stamp_duty, 2), round(gst, 2))
    total_charges = round(sum(rounded_components), 2)
    return TradeCostBreakdown(
        brokerage=rounded_components[0], stt=rounded_components[1],
        exchange_charges=rounded_components[2],
        sebi_charges=rounded_components[3], stamp_duty=rounded_components[4],
        gst=rounded_components[5], total_charges=total_charges,
        schedule_version=config.version,
        disclaimer=f"Indicative NSE schedule dated {config.effective_date}; broker-specific charges and option exercise/physical-settlement tax treatment may differ and are not fully modeled. Re-verify official charges before each release.",
    )
