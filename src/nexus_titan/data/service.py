"""Validated, provider-independent historical candle retrieval."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice

from nexus_titan.data.ohlcv import CandleQuery, MarketDataSource, OHLCVCandle
from nexus_titan.data.quality import DataQualityReport, inspect_candle_batch, timeframe_duration
from nexus_titan.data.sessions import MarketCalendar


class MarketDataSourceContractError(TypeError):
    """Raised when an adapter violates the MarketDataSource return contract."""


class MarketDataValidationError(ValueError):
    """Raised when a provider returns candles that fail quality validation."""

    def __init__(self, report: DataQualityReport) -> None:
        self.report = report
        problems = []
        if report.duplicate_timestamps:
            problems.append("duplicate timestamps")
        if report.out_of_order_pairs:
            problems.append("out-of-order candles")
        if report.missing_intervals:
            problems.append("missing intervals")
        if report.outside_query:
            problems.append("candles outside query bounds")
        if report.identity_mismatches:
            problems.append("symbol/timeframe identity mismatch")
        if report.outside_session:
            problems.append("candles outside configured session")
        super().__init__("market data validation failed: " + ", ".join(problems))


@dataclass(frozen=True, slots=True)
class ValidatedCandleBatch:
    """Immutable container for provider candles and their quality report."""

    candles: tuple[OHLCVCandle, ...]
    report: DataQualityReport


class MarketDataService:
    """Fetch candles through an adapter and reject invalid batches.

    This class performs no network work itself and has no broker/order methods.
    The injected source owns provider connectivity and credentials.
    """

    def __init__(
        self,
        source: MarketDataSource,
        *,
        calendar: MarketCalendar | None = None,
        expected_source: str | None = None,
        max_candles: int = 1_000_000,
    ) -> None:
        if not callable(getattr(source, "fetch_candles", None)):
            raise TypeError("source must implement fetch_candles(query)")
        if type(max_candles) is not int or not 1 <= max_candles <= 1_000_000:
            raise ValueError("invalid provider batch limit")
        if expected_source is not None and (type(expected_source) is not str
                or not 1 <= len(expected_source) <= 128 or expected_source.strip() != expected_source
                or not expected_source.isprintable()):
            raise ValueError("invalid expected provider label")
        self._source = source
        self._calendar = calendar
        self._expected_source = expected_source
        self._max_candles = max_candles

    def fetch_validated(self, query: CandleQuery, *,
                        completed_as_of: datetime | None = None,
                        max_latest_age_seconds: int | None = None) -> ValidatedCandleBatch:
        """Optional completed/fresh-candle checks for offline paper readiness.

        Provider labels and caller timestamps are not independently authenticated.
        This service cannot sandbox or impose timeouts on an injected adapter.
        """
        if not isinstance(query, CandleQuery):
            raise TypeError("CandleQuery required")
        interval = timeframe_duration(query.timeframe)
        if completed_as_of is not None:
            if (not isinstance(completed_as_of, datetime) or completed_as_of.tzinfo is None
                    or completed_as_of.utcoffset() is None):
                raise ValueError("timezone-aware as-of required")
            completed_as_of = completed_as_of.astimezone(timezone.utc)
        if max_latest_age_seconds is not None and (completed_as_of is None
                or type(max_latest_age_seconds) is not int
                or not 1 <= max_latest_age_seconds <= 86400):
            raise ValueError("bounded freshness requires an explicit as-of")
        received = self._source.fetch_candles(query)
        if not isinstance(received, Sequence) or isinstance(received, (str, bytes, bytearray)):
            raise MarketDataSourceContractError(
                "fetch_candles must return a sequence of OHLCVCandle objects"
            )
        if len(received) > self._max_candles:
            raise MarketDataSourceContractError("provider batch exceeds configured limit")
        candles = tuple(islice(received, self._max_candles + 1))
        if len(candles) > self._max_candles or len(candles) != len(received):
            raise MarketDataSourceContractError("provider batch size inconsistent or exceeds limit")
        invalid = tuple(index for index, item in enumerate(candles) if not isinstance(item, OHLCVCandle))
        if invalid:
            raise MarketDataSourceContractError(
                f"fetch_candles returned non-OHLCVCandle items at indices: {invalid}"
            )
        if self._expected_source is not None and any(c.source != self._expected_source for c in candles):
            raise MarketDataSourceContractError("provider label mismatch")
        report = inspect_candle_batch(candles, query, calendar=self._calendar)
        if not report.is_valid:
            raise MarketDataValidationError(report)
        if completed_as_of is not None:
            if len({c.source for c in candles}) > 1:
                raise MarketDataSourceContractError("mixed provider labels in completed feed")
            if any(b.timestamp - a.timestamp < interval for a, b in zip(candles, candles[1:])):
                raise MarketDataSourceContractError("overlapping completed candle intervals")
            try:
                closes = tuple(c.timestamp + interval for c in candles)
            except OverflowError as exc:
                raise MarketDataSourceContractError("candle close outside supported timestamp range") from exc
            if any(close > completed_as_of for close in closes):
                raise MarketDataSourceContractError("incomplete or future candle")
            if max_latest_age_seconds is not None and (not closes or
                    (completed_as_of - closes[-1]).total_seconds() > max_latest_age_seconds):
                raise MarketDataSourceContractError("missing or stale completed candle evidence")
        return ValidatedCandleBatch(candles=candles, report=report)
