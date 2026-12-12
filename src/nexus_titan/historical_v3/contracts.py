"""Offline dated contracts and explicit cash flows. No broker or authorization layer."""

from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def valid_number(x):
    return type(x) in (int, float) and isfinite(x) and 0 < x < 1e12


def timestamp(x):
    if type(x) != datetime or x.utcoffset() is None:
        raise ValueError("aware time required")
    return x.astimezone(IST)


@dataclass(frozen=True)
class Contract:
    symbol: str
    kind: str
    listed: date
    expiry: date
    lot: int
    source: str
    strike: float | None = None
    right: str | None = None

    def __post_init__(self):
        if self.symbol not in ("NIFTY", "BANKNIFTY") or self.kind not in (
            "FUTURES",
            "OPTIONS",
        ):
            raise ValueError("instrument")
        if (
            type(self.listed) != date
            or type(self.expiry) != date
            or self.listed > self.expiry
        ):
            raise ValueError("contract lifetime")
        if (
            type(self.lot) != int
            or not 1 <= self.lot <= 10000
            or type(self.source) != str
            or not self.source.strip()
        ):
            raise ValueError("lot provenance")
        if self.kind == "OPTIONS":
            if not valid_number(self.strike) or self.right not in ("CE", "PE"):
                raise ValueError("option terms")
        elif self.right is not None or self.strike is not None:
            raise ValueError("future has option terms")

    def check(self, at):
        if not self.listed <= timestamp(at).date() <= self.expiry:
            raise ValueError("outside contract lifetime")


@dataclass(frozen=True)
class Fill:
    contract: Contract
    at: datetime
    quantity: int
    price: float
    costs: float

    def __post_init__(self):
        self.contract.check(self.at)
        if (
            type(self.quantity) != int
            or not 0 < self.quantity <= 10**7
            or self.quantity % self.contract.lot
        ):
            raise ValueError("lot multiple")
        if (
            not valid_number(self.price)
            or type(self.costs) not in (int, float)
            or not 0 <= self.costs < 1e12
        ):
            raise ValueError("invalid fill")


def rollover(entry, close, reopen, margin_cash, margin_rate):
    """Long futures. Close old leg and open new leg separately. No synthetic continuous return."""
    a = entry.contract
    b = reopen.contract
    if (
        a != close.contract
        or entry.quantity != close.quantity
        or a.kind != "FUTURES"
        or b.kind != "FUTURES"
        or b.symbol != a.symbol
        or b.expiry <= a.expiry
    ):
        raise ValueError("invalid roll legs")
    if not entry.at < close.at <= reopen.at:
        raise ValueError("noncausal roll")
    if (
        not valid_number(margin_cash)
        or not valid_number(margin_rate)
        or margin_rate > 1
    ):
        raise ValueError("margin")
    margin = reopen.price * reopen.quantity * margin_rate
    if margin + reopen.costs > margin_cash:
        raise ValueError("insufficient new margin")
    return dict(
        realized_net=(close.price - entry.price) * entry.quantity
        - entry.costs
        - close.costs,
        new_entry_fee=reopen.costs,
        new_margin=margin,
        continuity_adjustment=0,
    )


def cash_settle_long_option(fill, official_index, asof, settlement_fees, reference):
    """A supplied final settlement price and actual fees are mandatory. No imputation from spot."""
    c = fill.contract
    asof = timestamp(asof)
    if (
        c.kind != "OPTIONS"
        or asof.date() != c.expiry
        or asof.hour * 60 + asof.minute < 930
        or asof < fill.at
        or type(reference) != str
        or not reference.strip()
    ):
        raise ValueError("missing settlement evidence")
    if (
        not valid_number(official_index)
        or type(settlement_fees) not in (int, float)
        or not 0 <= settlement_fees < 1e12
    ):
        raise ValueError("settlement inputs")
    intrinsic = max(0, (official_index - c.strike) * (1 if c.right == "CE" else -1))
    return (intrinsic - fill.price) * fill.quantity - fill.costs - settlement_fees
