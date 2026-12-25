"""Offline adapter, feed, execution and review acceptance regressions (no broker)."""
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from nexus_titan.data.ohlcv import CandleQuery, OHLCVCandle
from nexus_titan.data.service import MarketDataService, MarketDataSourceContractError
from nexus_titan.operations.stage133_fill_simulator import simulate_limit
from nexus_titan.operations.stage134_execution_costs import estimate_paper_costs
from nexus_titan.operations.stage136_execution_safety_gate import evaluate_execution_research
from nexus_titan.operations.stage141_historical_integrity import HistoricalBar, review_historical_bars
from nexus_titan.operations.stage142_backtest_validation import BacktestExecution, validate_backtest_execution
from nexus_titan.operations.stage143_shadow_reconciliation import PaperOrder, PaperFill, reconcile_shadow_orders
from nexus_titan.operations.stage144_research_acceptance import evaluate_research_acceptance

START = datetime(2026, 1, 1, 9, 15, tzinfo=timezone.utc)
QUERY = CandleQuery("NIFTY", "1m", START, START + timedelta(minutes=10))


def candle(i=0, source="fixture"):
    return OHLCVCandle("NIFTY", "1m", START + timedelta(minutes=i), 100, 105, 95, 102, 100, source)


class Source:
    def __init__(self, items):
        self.items = items
        self.calls = 0

    def fetch_candles(self, query):
        self.calls += 1
        return self.items


class MisreportedSequence(Sequence):
    def __len__(self):
        return 1

    def __getitem__(self, index):
        return candle()


@pytest.mark.parametrize("limit", [0, True, -1, 1_000_001, 1.0])
def test_batch_limit_requires_bounded_integer(limit):
    with pytest.raises(ValueError):
        MarketDataService(Source([]), max_candles=limit)


@pytest.mark.parametrize("items", [[candle(), candle(1)], MisreportedSequence()])
def test_large_or_misreported_response_blocked(items):
    with pytest.raises(MarketDataSourceContractError, match="limit|size"):
        MarketDataService(Source(items), max_candles=1).fetch_validated(QUERY)


def test_provider_label_not_identity_authentication():
    service = MarketDataService(Source([candle(source="other")]), expected_source="fixture")
    with pytest.raises(MarketDataSourceContractError, match="label"):
        service.fetch_validated(QUERY)


@pytest.mark.parametrize("label", ["", " fixture", "fixture\n", "x"*129, 1])
def test_invalid_provider_label(label):
    with pytest.raises(ValueError):
        MarketDataService(Source([]), expected_source=label)


@pytest.mark.parametrize("asof,age", [(START, 60), (START+timedelta(seconds=59), None),
                                        (START+timedelta(minutes=3), 60)])
def test_incomplete_or_stale_candle_blocked(asof, age):
    with pytest.raises(MarketDataSourceContractError):
        MarketDataService(Source([candle()])).fetch_validated(
            QUERY, completed_as_of=asof, max_latest_age_seconds=age)


def test_freshness_boundary_and_empty_feed():
    asof = START + timedelta(minutes=2)
    result = MarketDataService(Source([candle()]), expected_source="fixture").fetch_validated(
        QUERY, completed_as_of=asof, max_latest_age_seconds=60)
    assert len(result.candles) == 1 and result.report.is_valid
    with pytest.raises(MarketDataSourceContractError, match="missing"):
        MarketDataService(Source([])).fetch_validated(
            QUERY, completed_as_of=asof, max_latest_age_seconds=60)


@pytest.mark.parametrize("asof,age", [(None, 60), (START.replace(tzinfo=None), 60),
                                        (START, True), (START, 86401), (START, 0)])
def test_invalid_freshness_configuration_never_calls_adapter(asof, age):
    source = Source([])
    with pytest.raises(ValueError):
        MarketDataService(source).fetch_validated(QUERY, completed_as_of=asof, max_latest_age_seconds=age)
    assert source.calls == 0


def test_untyped_query_never_calls_adapter():
    source = Source([])
    with pytest.raises(TypeError):
        MarketDataService(source).fetch_validated("NIFTY")
    assert source.calls == 0


def historical(timestamp=START, **kw):
    data = dict(timestamp=timestamp, open=100, high=105, low=95, close=102, volume=100)
    data.update(kw)
    return HistoricalBar(**data)


def test_dst_fold_compares_absolute_instants():
    zone = ZoneInfo("America/New_York")
    first = datetime(2026, 11, 1, 1, 59, tzinfo=zone, fold=0)
    second = datetime(2026, 11, 1, 1, 0, tzinfo=zone, fold=1)
    assert review_historical_bars([historical(first), historical(second)], source="fixture").accepted


@pytest.mark.parametrize("kw,reason", [({"open": 10**1000}, "invalid_price"),
    ({"volume": 10**19}, "invalid_volume"), ({"close": True}, "invalid_price")])
def test_historical_numeric_limits(kw, reason):
    assert reason in review_historical_bars([historical(**kw)], source="fixture").reasons


@pytest.mark.parametrize("source,interval", [(" x", 1), ("x"*129, 1), ("fixture", 525601)])
def test_historical_configuration_bounds(source, interval):
    with pytest.raises(ValueError):
        review_historical_bars([historical()], source=source, interval_minutes=interval)


@pytest.mark.parametrize("change", [
    {"quantity": 1_000_001}, {"bid_size": 1_000_001}, {"ask_size": True},
    {"ask": 10**1000}, {"bid": 1e-9}, {"slippage": 1e9}, {"side": []},
])
def test_simulator_bounds(change):
    kw = dict(side="BUY", quantity=10, limit_price=102, bid=100, ask=101,
              bid_size=10, ask_size=10, slippage=0)
    kw.update(change)
    with pytest.raises(ValueError):
        simulate_limit(**kw)


@pytest.mark.parametrize("change", [
    {"quantity": 1_000_001}, {"price": 10**1000}, {"price": 1e-9},
    {"brokerage_flat": 10**1000}, {"fee_rate": True},
])
def test_cost_bounds(change):
    kw = dict(quantity=10, price=100, brokerage_flat=20, fee_rate=.001)
    kw.update(change)
    with pytest.raises(ValueError):
        estimate_paper_costs(**kw)


@pytest.mark.parametrize("orders,fills", [
    ([PaperOrder(" O", 1)], []),
    ([PaperOrder("O", 1_000_001)], []),
    ([PaperOrder("O", 1)], [PaperFill("F\n", "O", 1, 100)]),
    ([PaperOrder("O", 1)], [PaperFill("F", "O", 1, 10**1000)]),
    ([PaperOrder("O", 1)], [PaperFill("F", "O", 1_000_001, 100)]),
    ([PaperOrder("O", 1)]*100_001, []),
])
def test_malformed_or_oversized_shadow_evidence(orders, fills):
    with pytest.raises(ValueError):
        reconcile_shadow_orders(orders, fills)


def reports():
    h = review_historical_bars([historical()], source="fixture")
    b = validate_backtest_execution(BacktestExecution(1000, 40, 20, 15, 25, 900))
    s = reconcile_shadow_orders([PaperOrder("O", 10)], [PaperFill("F", "O", 10, 100)])
    return h, b, s


@pytest.mark.parametrize("change", [
    {"total_filled_quantity": 0}, {"total_filled_quantity": 1_000_001},
    {"order_count": 2}, {"fill_count": 11},
])
def test_inconsistent_accepted_shadow_report_blocked(change):
    h, b, s = reports()
    result = evaluate_research_acceptance(h, b, replace(s, **change))
    assert not result.accepted_for_review and not result.promotion_authorized
    assert not result.live_authorized


@pytest.mark.parametrize("cost", [0, -1])
def test_no_cost_evidence_cannot_pass(cost):
    h, b, s = reports()
    assert not evaluate_research_acceptance(h, replace(b, total_costs=cost), s).accepted_for_review


@pytest.mark.parametrize("value", [float("inf"), float("nan"), True, 10**1000])
def test_invalid_financial_report_rejected(value):
    h, b, s = reports()
    with pytest.raises(ValueError):
        evaluate_research_acceptance(h, replace(b, calculated_net_pnl=value), s)


def test_end_to_end_offline_provider_to_review_and_no_authority():
    batch = MarketDataService(Source([candle(), candle(1)]), expected_source="fixture").fetch_validated(
        QUERY, completed_as_of=START+timedelta(minutes=2), max_latest_age_seconds=1)
    h = review_historical_bars([HistoricalBar(c.timestamp, float(c.open), float(c.high),
        float(c.low), float(c.close), int(c.volume)) for c in batch.candles], source="fixture")
    execution = evaluate_execution_research(side="BUY", quantity=10, limit_price=102,
        bid=100, ask=101, bid_size=10, ask_size=10, slippage=0, brokerage_flat=20, fee_rate=.001)
    s = reconcile_shadow_orders([PaperOrder("O", 10)],
        [PaperFill("F", "O", execution.fill.filled, execution.fill.average_price)])
    b = validate_backtest_execution(BacktestExecution(100, 20, 1, 1, 0, 78))
    result = evaluate_research_acceptance(h, b, s)
    assert result.status == "HUMAN_REVIEW" and result.accepted_for_review
    assert not result.promotion_authorized and not result.live_authorized
    assert not execution.paper_execution_authorized and not execution.broker_order_authorized
