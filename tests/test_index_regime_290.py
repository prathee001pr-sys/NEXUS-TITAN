"""Stage 290 causal research acceptance tests."""
from datetime import datetime, timedelta, timezone
import pytest
from nexus_titan.research.index_regime_290 import causal_regimes, validate_day

IST = timezone(timedelta(hours=5, minutes=30))
BASE = int(datetime(2026, 12, 21, 9, 15, tzinfo=IST).timestamp())


def day(n=375):
    return [{"timestamp": BASE + i * 60, "open": "100", "high": "102", "low": "99", "close": "101"} for i in range(n)]


def test_full_day_and_causal_count():
    result = causal_regimes(day())
    assert result["status"] == "PASS"
    assert len(result["observations"]) == 356
    assert result["broker_orders"] == 0


def test_short_day_is_excluded():
    assert causal_regimes(day(70))["status"] == "EXCLUDED"


def test_future_changes_do_not_affect_past():
    original = day()
    changed = day()
    changed[-1]["close"] = "101.5"
    assert causal_regimes(original)["observations"][:-1] == causal_regimes(changed)["observations"][:-1]


def test_duplicate_timestamp_rejected():
    rows = day()
    rows[8]["timestamp"] = rows[7]["timestamp"]
    with pytest.raises(ValueError):
        validate_day(rows)


def test_ohlc_violation_rejected():
    rows = day()
    rows[4]["high"] = "100"
    with pytest.raises(ValueError):
        validate_day(rows)


def test_invalid_price_rejected():
    rows = day()
    rows[0]["close"] = "NaN"
    with pytest.raises(ValueError):
        validate_day(rows)
