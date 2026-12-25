"""Bounded private F&O sample row inspection; no normalization or execution."""
from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import hashlib
import io
import re

from nexus_titan.data.fo_vendor_sample_screen import (
    MAX_HEADER_BYTES, REQUIRED, VendorSampleBlocked, inspect_vendor_header,
    read_header,
)

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 50_000
MAX_LINE = 16384
PRICE = re.compile(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?")
COUNT = re.compile(r"(?:0|[1-9][0-9]{0,12})")
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+05:30")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
SYMBOL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def _price(value):
    if not PRICE.fullmatch(value) or not 0 < Decimal(value) <= 1_000_000_000:
        raise VendorSampleBlocked("Invalid positive price")
    return Decimal(value)


def _count(value, positive=False):
    if not COUNT.fullmatch(value):
        raise VendorSampleBlocked("Invalid integer quantity")
    n = int(value)
    if positive and n == 0:
        raise VendorSampleBlocked("Invalid zero lot size")
    return n


def _day(value):
    if not DAY.fullmatch(value):
        raise VendorSampleBlocked("Invalid contract date")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise VendorSampleBlocked("Invalid contract date") from exc


def inspect_vendor_rows(stream, *, role, mapping, session_date,
                        byte_budget=MAX_BYTES, row_budget=MAX_ROWS):
    """Validate one declared normal NSE day, in chronological source order.

    Options may contain multiple contracts. Futures must describe one
    contract and minute-opening labels. Strict positive two-sided quotes
    only; zero displayed size is counted as non-executable, not filled.
    No market records are retained or returned. This is not source acceptance.
    """
    if (type(session_date) is not date or type(byte_budget) is not int
            or not 1 <= byte_budget <= MAX_BYTES or type(row_budget) is not int
            or not 1 <= row_budget <= MAX_ROWS):
        raise VendorSampleBlocked("Invalid session or budget")
    digest = hashlib.sha256()
    total = 0

    def line(limit):
        nonlocal total
        raw = stream.readline(min(limit, byte_budget - total) + 1)
        if type(raw) is not bytes or len(raw) > limit or total + len(raw) > byte_budget:
            raise VendorSampleBlocked("Sample byte or line budget exceeded")
        total += len(raw)
        digest.update(raw)
        return raw

    raw = line(MAX_HEADER_BYTES)
    screen = inspect_vendor_header(io.BytesIO(raw), role=role, mapping=mapping)
    if screen["status"] != "HEADER_COVERAGE_ONLY":
        raise VendorSampleBlocked("Required columns missing")
    header = read_header(io.BytesIO(raw))
    indices = {field: header.index(mapping[field]) for field in REQUIRED[role]}
    last = first = None
    seen_at_stamp = set()
    contracts = {}
    reverse_contracts = {}
    rows = gaps = zero_depth = 0
    while True:
        raw = line(MAX_LINE)
        if not raw:
            break
        rows += 1
        if rows > row_budget:
            raise VendorSampleBlocked("Sample row budget exceeded")
        try:
            values = list(csv.reader(io.StringIO(raw.decode("utf-8")), strict=True))
        except (UnicodeError, csv.Error) as exc:
            raise VendorSampleBlocked("Malformed CSV row") from exc
        if (len(values) != 1 or len(values[0]) != len(header)
                or any(len(x) > 256 or not x.isprintable() for x in values[0])):
            raise VendorSampleBlocked("Malformed CSV row")
        v = {field: values[0][i] for field, i in indices.items()}
        if not STAMP.fullmatch(v["timestamp"]):
            raise VendorSampleBlocked("Explicit IST timestamp required")
        try:
            stamp = datetime.fromisoformat(v["timestamp"])
        except ValueError as exc:
            raise VendorSampleBlocked("Invalid timestamp") from exc
        if (stamp.date() != session_date or not time(9, 15) <= stamp.time() <= time(15, 30)
                or (last is not None and stamp < last)):
            raise VendorSampleBlocked("Outside session or unordered rows")
        if stamp != last:
            seen_at_stamp.clear()
        symbol = v["symbol"]
        if not SYMBOL.fullmatch(symbol) or symbol in seen_at_stamp:
            raise VendorSampleBlocked("Invalid symbol or duplicate observation")
        seen_at_stamp.add(symbol)
        expiry = _day(v["expiry_date"])
        if expiry < session_date:
            raise VendorSampleBlocked("Expired contract")
        lot = _count(v["lot_size"], positive=True)
        _count(v["volume"])
        _count(v["open_interest"])
        if role == "futures":
            if (v["exchange"] != "NSE" or v["segment"] != "FUTURES"
                    or stamp.second or stamp.microsecond or stamp.time() >= time(15, 30)):
                raise VendorSampleBlocked("Unsupported futures label")
            op, hi, lo, cl = (_price(v[k]) for k in ("open", "high", "low", "close"))
            if not lo <= min(op, cl) <= max(op, cl) <= hi:
                raise VendorSampleBlocked("Invalid OHLC")
            if contracts and symbol not in contracts:
                raise VendorSampleBlocked("Only one futures contract per sample")
            identity = (expiry,)
            if last is not None:
                gaps += (stamp-last)//timedelta(minutes=1)-1
        else:
            if v["underlying"] not in ("NIFTY", "BANKNIFTY") or v["option_type"] not in ("CE", "PE"):
                raise VendorSampleBlocked("Unsupported option identity")
            strike = _price(v["strike"])
            bid, ask = _price(v["bid"]), _price(v["ask"])
            _price(v["ltp"])
            _price(v["underlying_spot"])
            if bid > ask:
                raise VendorSampleBlocked("Crossed quote")
            bid_qty, ask_qty = _count(v["bid_quantity"]), _count(v["ask_quantity"])
            zero_depth += int(bid_qty == 0 or ask_qty == 0)
            identity = (v["underlying"], expiry, strike, v["option_type"])
        if symbol in contracts and contracts[symbol] != (identity, lot):
            raise VendorSampleBlocked("Contract metadata drift")
        if identity in reverse_contracts and reverse_contracts[identity] != symbol:
            raise VendorSampleBlocked("Ambiguous contract aliases")
        contracts[symbol] = (identity, lot)
        reverse_contracts[identity] = symbol
        first = first or stamp
        last = stamp
    if not rows:
        raise VendorSampleBlocked("No market rows")
    return {
        "schema": "titan.fo.vendor-row-screen.v1",
        "status": "ROW_SHAPE_INSPECTED_ONLY",
        "role": role, "session_date": session_date.isoformat(),
        "rows_validated": rows, "contract_count": len(contracts),
        "bytes": total, "sha256": digest.hexdigest(),
        "first_label": first.isoformat(), "last_label": last.isoformat(),
        "within_window_missing_minutes": gaps if role == "futures" else None,
        "zero_side_depth_rows": zero_depth if role == "options" else None,
        "actual_market_data_verified": False,
        "timestamp_semantics_verified": False,
        "quantity_units_verified": False,
        "contract_metadata_verified": False,
        "calendar_verified": False,
        "complete_market_coverage_verified": False,
        "license_verified": False,
        "execution_depth_verified": False,
        "eligible_for_stage59": False,
        "real_replay_verified": False,
        "paper_order_authorized": False,
        "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }
