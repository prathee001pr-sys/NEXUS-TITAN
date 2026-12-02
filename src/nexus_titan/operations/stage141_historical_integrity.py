from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import isfinite


@dataclass(frozen=True)
class HistoricalBar:
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class IntegrityReport:
    accepted: bool
    bar_count: int
    reasons: tuple[str, ...]
    research_authorized: bool = False
    live_authorized: bool = False


def review_historical_bars(
    bars,
    *,
    source: str,
    interval_minutes: int = 1,
) -> IntegrityReport:
    if (type(source) is not str or not 1 <= len(source) <= 128
            or source.strip() != source or not source.isprintable()):
        raise ValueError("Data source required")

    if type(interval_minutes) is not int or not 1 <= interval_minutes <= 525600:
        raise ValueError("Invalid interval")

    if type(bars) not in (list, tuple) or not 1 <= len(bars) <= 1_000_000:
        raise ValueError("Nonempty bars required")

    reasons = []
    previous = None

    for bar in bars:
        if not isinstance(bar, HistoricalBar):
            raise TypeError("HistoricalBar required")

        if (
            not isinstance(bar.timestamp, datetime)
            or bar.timestamp.tzinfo is None
            or bar.timestamp.utcoffset() is None
        ):
            reasons.append("missing_timezone")
        else:
            # Compare absolute instants, not wall times across a DST fold.
            try:
                timestamp = bar.timestamp.astimezone(timezone.utc)
            except (OverflowError, ValueError):
                reasons.append("invalid_timestamp")
                timestamp = None
            if timestamp is not None and previous is not None:
                if timestamp == previous:
                    reasons.append("duplicate_timestamp")
                elif timestamp < previous:
                    reasons.append("unordered_timestamp")
                elif (
                    timestamp - previous
                    != timedelta(minutes=interval_minutes)
                ):
                    reasons.append("missing_or_irregular_interval")

            previous = timestamp

        prices = (bar.open, bar.high, bar.low, bar.close)

        if any(
            type(price) not in (int, float)
            or not 0 < price <= 1e12
            or not isfinite(price)
            for price in prices
        ):
            reasons.append("invalid_price")
        elif (
            bar.high < max(bar.open, bar.close, bar.low)
            or bar.low > min(bar.open, bar.close, bar.high)
        ):
            reasons.append("invalid_ohlc")

        if type(bar.volume) is not int or not 0 <= bar.volume <= 10**18:
            reasons.append("invalid_volume")

    unique_reasons = tuple(dict.fromkeys(reasons))

    return IntegrityReport(
        accepted=not unique_reasons,
        bar_count=len(bars),
        reasons=unique_reasons,
        research_authorized=False,
        live_authorized=False,
    )
