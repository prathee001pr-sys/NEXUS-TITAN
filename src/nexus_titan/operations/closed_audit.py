"""Recalculate flat synthetic supervisor reports from executed quantities and prices."""
from datetime import datetime
from decimal import Decimal
import re


def _require(ok):
    if not ok:
        raise ValueError("Inconsistent closed ledger")


def _amount(s):
    _require(type(s) is str and re.fullmatch(r"-?[0-9]{1,12}(?:\.[0-9]{1,6})?", s))
    return Decimal(s)


def audit_closed(report, initial):
    """Reconcile against stated fees. This cannot certify the fee schedule."""
    _require(type(initial) is int and initial > 0 and report["synthetic"] is True)
    _require(report["state"] == "HALTED" and report["paused"] is True)
    _require(report["positions"] == {} and report["pending"] == {} and report["closed"])
    _require(type(report["broker_orders_transmitted"]) is int and report["broker_orders_transmitted"] == 0)
    for flag in ("paper_order_authorized", "live_trading_authorized", "strategy_promotion_authorized"):
        _require(report[flag] is False)
    origins = set()
    gross = fees = Decimal(0)
    fills = 0
    for trade in report["closed"]:
        origin = trade["origin"]
        _require(origin and origin not in origins)
        origins.add(origin)
        units = trade["units"]
        entry = _amount(trade["entry"])
        _require(type(units) is int and 0 < units <= 10000000 and entry > 0)
        last = datetime.fromisoformat(trade["opened"])
        _require(last.utcoffset() is not None)
        delta = -entry * units
        costs = _amount(trade["fees"])
        exit_cost = Decimal(0)
        for fill in trade["fills"]:
            qty = fill["units"]
            at = datetime.fromisoformat(fill["at"])
            price, charge = _amount(fill["price"]), _amount(fill["fee"])
            _require(type(qty) is int and 0 < qty <= units and price > 0 and charge >= 0)
            _require(at.utcoffset() is not None and at > last)
            units -= qty
            exit_cost += charge
            delta += qty * price
            last = at
            fills += 1
        _require(units == 0 and last == datetime.fromisoformat(trade["closed"]))
        _require(exit_cost <= costs and delta-costs == _amount(trade["net"]))
        fees += costs
        gross += delta
    net = gross-fees
    _require(_amount(report["fees"]) == fees and _amount(report["realized"]) == net)
    _require(_amount(report["cash"]) == _amount(report["equity"]) == initial+net)
    _require(_amount(report["unrealized"]) == 0)
    return dict(synthetic=True, trades=len(origins), exits=fills, gross=str(gross),
                fees=str(fees), net=str(net), cash=str(initial+net), broker_orders_transmitted=0)
