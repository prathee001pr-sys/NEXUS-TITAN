"""Preflight vendor CSV samples before normalization or paid acquisition.

Header coverage is not evidence of data correctness, rights, or executable
market depth. No column aliases are guessed, and no market rows are read.
"""
from __future__ import annotations

import csv
import io

MAX_HEADER_BYTES = 16384
MAX_COLUMNS = 128
REQUIRED = {
    "futures": (
        "timestamp", "symbol", "exchange", "segment", "expiry_date",
        "lot_size", "open", "high", "low", "close", "volume", "open_interest",
    ),
    "options": (
        "timestamp", "symbol", "underlying", "expiry_date", "strike",
        "option_type", "bid", "ask", "ltp", "volume", "open_interest",
        "underlying_spot", "lot_size", "bid_quantity", "ask_quantity",
    ),
}


class VendorSampleBlocked(ValueError):
    """Malformed or unsupported sample declaration."""


def read_header(stream):
    """Read only a bounded, single physical CSV header line from a binary stream."""
    raw = stream.readline(MAX_HEADER_BYTES + 1)
    if type(raw) is not bytes or not raw or len(raw) > MAX_HEADER_BYTES:
        raise VendorSampleBlocked("Missing or oversized CSV header")
    try:
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True))
    except (UnicodeError, csv.Error) as exc:
        raise VendorSampleBlocked("Invalid CSV header encoding or quoting") from exc
    if len(rows) != 1:
        raise VendorSampleBlocked("Expected exactly one header row")
    header = tuple(rows[0])
    if (not 1 <= len(header) <= MAX_COLUMNS
            or any(not name or len(name) > 128 or name != name.strip()
                   or not name.isprintable() for name in header)
            or len({name.casefold() for name in header}) != len(header)):
        raise VendorSampleBlocked("Invalid or ambiguous CSV header")
    return header


def inspect_vendor_header(stream, *, role, mapping):
    """Map required semantics explicitly to exact supplied column names.

    A missing mapping or absent mapped column is a blocker. Metadata that
    resides in a separate contract file must later be joined using verified
    identities; this strict single-file screen does not perform such joins.
    """
    if type(role) is not str or role not in REQUIRED:
        raise VendorSampleBlocked("Unsupported sample role")
    fields = REQUIRED[role]
    if type(mapping) is not dict or len(mapping) > len(fields):
        raise VendorSampleBlocked("Explicit bounded mapping required")
    if any(type(k) is not str or k not in fields or type(v) is not str
           or not v or len(v) > 128 for k, v in mapping.items()):
        raise VendorSampleBlocked("Invalid semantic mapping")
    if len({v.casefold() for v in mapping.values()}) != len(mapping):
        raise VendorSampleBlocked("One source column cannot satisfy two semantics")
    header = read_header(stream)
    missing = [field for field in fields if mapping.get(field) not in header]
    return {
        "schema": "titan.fo.vendor-header-screen.v1",
        "role": role,
        "status": "MISSING_REQUIRED_COLUMNS" if missing else "HEADER_COVERAGE_ONLY",
        "required_count": len(fields),
        "matched_count": len(fields) - len(missing),
        "missing_fields": missing,
        "rows_validated": 0,
        "actual_market_data_verified": False,
        "timestamp_semantics_verified": False,
        "quantity_units_verified": False,
        "contract_metadata_verified": False,
        "license_verified": False,
        "execution_depth_verified": False,
        "eligible_for_stage59": False,
        "real_replay_verified": False,
        "paper_order_authorized": False,
        "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }
