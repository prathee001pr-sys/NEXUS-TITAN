"""Causal, read-only index market-regime research. No trading decisions."""
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from math import isfinite

FIELDS = ("open", "high", "low", "close")
FULL_DAY = 375


def _price(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValueError("invalid price type")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("invalid price") from None
    if not number.is_finite() or number <= 0:
        raise ValueError("nonpositive or nonfinite price")
    return number


def validate_day(rows, *, expected=FULL_DAY):
    """Accept only full, strictly ordered, minute-spaced trading sessions."""
    if len(rows) != expected:
        return {"status": "SHORT_OR_LONG_DAY", "rows": len(rows)}
    previous = None
    day = None
    for row in rows:
        if not isinstance(row, dict) or set(FIELDS + ("timestamp",)) - set(row):
            raise ValueError("missing fields")
        stamp = row["timestamp"]
        if type(stamp) is not int or stamp % 60:
            raise ValueError("timestamp must be integer minute epoch")
        local_day = datetime.fromtimestamp(stamp, __import__("datetime").timezone(__import__("datetime").timedelta(hours=5, minutes=30))).date()
        if day is None:
            day = local_day
        if local_day != day or (previous is not None and stamp - previous != 60):
            raise ValueError("day or minute continuity violation")
        previous = stamp
        o, h, l, c = (_price(row[k]) for k in FIELDS)
        if l > min(o, c) or h < max(o, c) or h < l:
            raise ValueError("OHLC bounds violation")
    return {"status": "PASS", "rows": len(rows), "date": day.isoformat()}


def causal_regimes(rows, *, lookback=20):
    """Classify bar t using bars <=t only. No future return or trade signal."""
    if type(lookback) is not int or lookback < 3:
        raise ValueError("invalid lookback")
    checked = validate_day(rows)
    if checked["status"] != "PASS":
        return {"status": "EXCLUDED", "reason": checked["status"], "observations": []}
    closes = [_price(row["close"]) for row in rows]
    highs = [_price(row["high"]) for row in rows]
    lows = [_price(row["low"]) for row in rows]
    output = []
    for i in range(lookback - 1, len(rows)):
        prior = closes[i - lookback + 1]
        movement = (closes[i] - prior) / prior
        range_ratio = (max(highs[i - lookback + 1:i + 1]) - min(lows[i - lookback + 1:i + 1])) / prior
        if range_ratio >= Decimal("0.02"):
            regime = "HIGH_RANGE"
        elif movement >= Decimal("0.005"):
            regime = "UP_TREND"
        elif movement <= Decimal("-0.005"):
            regime = "DOWN_TREND"
        else:
            regime = "SIDEWAYS"
        output.append({"timestamp": rows[i]["timestamp"], "regime": regime})
    return {"status": "PASS", "observations": output, "counts": dict(Counter(x["regime"] for x in output)), "research_only": True, "broker_orders": 0}
