"""Synthetic contract-minute pilot cases. Exchange files stay outside CI."""

from collections import Counter
from datetime import timedelta, datetime
from decimal import Decimal
import csv
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from nexus_titan.data.fo_pilot import (
    COLUMNS,
    IST,
    NSE_MEMBER,
    JAN_DAYS,
    _nse_minutes,
    contracts,
)
from nexus_titan.research.fo_pilot import evaluate, persist_study
from nexus_titan.self_improvement.engine import LearningStore
from scripts.research_fo_contract_minutes import main


def bar(i, *, side="CE", day=JAN_DAYS[0], close=None):
    ts = datetime.combine(day, datetime.min.time(), IST).replace(
        hour=9, minute=15
    ) + timedelta(minutes=i)
    price = 100 + i if close is None else close
    return dict(
        timestamp=ts.isoformat(),
        open=price,
        high=price + 1,
        low=price - 1,
        close=price,
        volume=100,
        open_interest=200,
        trading_day=day.isoformat(),
        symbol="NIFTY",
        strike=18000,
        option_type=side,
        expiry="2023-01-25",
    )


def evaluate_csv(path, rows):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return evaluate(
        path, "NIFTY", csv_sha256=hashlib.sha256(path.read_bytes()).hexdigest()
    )


def test_csv_fold_has_no_cross_contract_overnight_or_gap_labels(tmp_path):
    rows = [bar(i) for i in range(22)]
    rows.extend(bar(i, side="PE") for i in [*range(15), *range(16, 30)])
    rows.extend(bar(i, day=JAN_DAYS[1]) for i in range(10))
    report = evaluate_csv(tmp_path / "s.csv", list(reversed(rows)) + [rows[0]])
    pooled = report["markets"]["NIFTY"]
    assert pooled["correct_directions"] == pooled["directional_predictions"] == 7
    assert pooled["scored_contract_sessions"] == 1
    assert report["intake"]["identical_rows_collapsed"] == 1
    assert report["evolve_review"]["status"] == "INCOMPLETE_COHORT"
    assert pooled["option_bar_model"]["isolated_fold_accounts"] == 1


@pytest.mark.parametrize(
    "change",
    [{"close": 103}, {"open_interest": 99}, {"volume": 101}],
    ids=["ohlc", "oi", "quantity"],
)
def test_conflicting_bars_block(tmp_path, change):
    r = bar(0)
    with pytest.raises(ValueError):
        evaluate_csv(tmp_path / "s.csv", [r, r | change])


def test_wrong_pin_blocks_before_memory(tmp_path, capsys):
    p = tmp_path / "s.csv"
    p.write_text("private-name")
    db = tmp_path / "m.db"
    assert (
        main(
            [
                "--profile",
                "NIFTY",
                "--input",
                str(p),
                "--csv-sha256",
                "0" * 64,
                "--memory",
                str(db),
            ]
        )
        == 2
    )
    assert not db.exists() and str(p) not in capsys.readouterr().out


def test_duplicate_trade_ids_and_ambiguous_seconds(tmp_path):
    def archive(rows):
        data = io.BytesIO()
        with ZipFile(data, "w") as z:
            z.writestr(NSE_MEMBER, "".join(rows))
        return data.getvalue()

    def trade(i, t, price):
        return f"{i}|NIFTY|OPTIDX|20250102|CE|0|24000.0|{t}|{price}|75\n"

    a, b, c = trade(1, "09:15:03", 5), trade(2, "09:15:03", 6), trade(3, "09:16:12", 7)
    stats = Counter()
    selected = _nse_minutes(archive([c, b, a]), contracts("nse-trades"), stats)
    assert stats["ambiguous_minutes_excluded"] == 1 and len(selected) == 1
    assert next(iter(selected.values()))[0].close == 7
    with pytest.raises(ValueError, match="duplicate trade"):
        _nse_minutes(archive([c, c]), contracts("nse-trades"), Counter())


def test_recovery_idempotent_and_transaction_conflict_rolls_back(tmp_path):
    path = tmp_path / "s.csv"
    db = tmp_path / "m.db"
    report = evaluate_csv(path, [bar(i) for i in range(22)])
    assert persist_study(report, LearningStore(db)) == 2
    assert persist_study(report, LearningStore(db)) == 0
    changed = evaluate_csv(
        path,
        [bar(i, day=JAN_DAYS[1]) for i in range(22)]
        + [bar(i, close=103 + i) for i in range(22)],
    )
    changed[
        "sessions"
    ].reverse()  # First insert a distinct identity, then encounter conflict.
    with pytest.raises(ValueError, match="different evidence"):
        persist_study(changed, LearningStore(db))
    assert len(LearningStore(db).list_learnings()) == 2


def test_real_data_path_uses_veto_and_reconciles_modeled_charges(tmp_path, monkeypatch):
    from nexus_titan.risk.authoritative_risk import AuthoritativeRiskEngine
    from nexus_titan.risk.portfolio_risk import PreTradeRiskResult

    rows = [bar(i) for i in range(42)]
    path = tmp_path / "s.csv"
    report = evaluate_csv(path, rows)
    model = report["markets"]["NIFTY"]["option_bar_model"]
    assert model["closed_trades"] > 0 and model["modeled_costs_inr"] > 0
    assert model["gross_inr"] == pytest.approx(
        model["net_after_modeled_fees_inr"] + model["modeled_costs_inr"]
    )
    monkeypatch.setattr(
        AuthoritativeRiskEngine,
        "size_and_validate",
        lambda *a, **k: PreTradeRiskResult(False, 0, 0, 0, 0, "test veto"),
    )
    denied = evaluate_csv(path, rows)["markets"]["NIFTY"]["option_bar_model"]
    assert denied["risk_rejections"] > 0 and denied["closed_trades"] == 0


def test_later_date_comparison_has_no_authority_and_memory_is_stable(tmp_path):
    rows = [
        bar(i, side=s, day=d) for s in ("CE", "PE") for d in JAN_DAYS for i in range(42)
    ]
    report = evaluate_csv(tmp_path / "c.csv", rows)
    stress = report["markets"]["NIFTY"]["sensitivity_and_day_resampling"]
    assert stress["scored_days"] == 8 and stress["bootstrap"]["draws"] == 1000
    assert stress["bootstrap"]["p05_sum_inr"] <= stress["bootstrap"]["p95_sum_inr"]
    review = report["evolve_review"]
    assert review["discovery_end"] < review["validation_start"]
    assert review["independent_validation_verified"] is False
    assert (
        report["strategy_promotion_authorized"] is False
        and report["broker_orders_transmitted"] == 0
    )
    store = LearningStore(tmp_path / "m.db")
    assert persist_study(report, store) == 18 and persist_study(report, store) == 0


def test_historical_costs_flat_fee_and_dated_rates():
    from nexus_titan.cost.charges import IndianCostConfig, calculate_indian_trade_costs

    cfg = IndianCostConfig(
        option_brokerage_flat=20,
        stt_options_sell_pct=0.05,
        exchange_turnover_options_pct=0.053,
    )
    fee = calculate_indian_trade_costs("SELL", 100, 50, "OPTIONS", cfg)
    assert (
        fee.brokerage,
        fee.stt,
        fee.exchange_charges,
        fee.gst,
        fee.total_charges,
    ) == (20, 2.5, 2.65, 4.08, 29.24)
    assert (
        calculate_indian_trade_costs("BUY", 100, 50, "OPTIONS", cfg).stamp_duty == 0.15
    )


def test_publishers_parquet_and_csv_normalization_agree(tmp_path):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq
    from nexus_titan.data.fo_pilot import _vendor_minutes

    rows = [bar(i) for i in range(22)]
    table = pa.Table.from_pylist(rows)
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    output = _vendor_minutes(
        buffer.getvalue(), "parquet", contracts("NIFTY"), Counter()
    )
    assert len(output) == 22 and sum(bar.volume for bar, _ in output.values()) == 2200
    stream = io.StringIO()
    w = csv.DictWriter(stream, COLUMNS)
    w.writeheader()
    w.writerows(rows)
    assert output == _vendor_minutes(
        stream.getvalue().encode(), "csv", contracts("NIFTY"), Counter()
    )


def test_incremental_source_adds_only_new_session_and_lineage(tmp_path):
    baseline = [bar(i) for i in range(22)]
    path = tmp_path / "s.csv"
    store = LearningStore(tmp_path / "m.db")
    assert persist_study(evaluate_csv(path, baseline), store) == 2
    reported = evaluate_csv(
        path, baseline + [bar(i, day=JAN_DAYS[1]) for i in range(22)]
    )
    assert persist_study(reported, store) == 2
    assert len(store.list_learnings(topic="fo-historical-directional")) == 2
    assert len(store.list_learnings(topic="fo-historical-source-version")) == 2


def test_quantity_diagnostics_keeps_raw_values_and_label_variants():
    from types import SimpleNamespace
    from nexus_titan.data.fo_pilot import _quantity_diagnostics
    def row(hour, minute, volume, oi):
        stamp = datetime.combine(JAN_DAYS[0], datetime.min.time(), IST).replace(hour=hour, minute=minute)
        return stamp, SimpleNamespace(volume=Decimal(volume)), Decimal(oi)
    observed = [row(15, 29, 2, 4), row(15, 30, 3, 5)]
    result = _quantity_diagnostics(observed, {"CONTRACTS": "5", "OPEN_INT": "250"}, 50)
    assert result["has_1530_label"] is True
    regular = result["variants"]["regular_labels"]
    full = result["variants"]["including_1530_label"]
    assert regular["vendor_volume_raw"] == 2
    assert full["vendor_volume_raw"] == 5
    assert full["volume_delta_in_assumed_units"]["vendor_as_units"] == -245
    assert full["exact_volume_matches"] == ["vendor_as_contracts"]
    assert full["exact_oi_matches"] == ["vendor_as_contracts_exchange_as_units"]
    assert result["quantity_convention_verified"] is False
    assert result["liquidity_evidence_verified"] is False


def test_quantity_diagnostics_zero_and_missing_regular_labels_are_not_proof():
    from types import SimpleNamespace
    from nexus_titan.data.fo_pilot import _quantity_diagnostics
    stamp = datetime.combine(JAN_DAYS[0], datetime.min.time(), IST).replace(hour=15, minute=30)
    observed = [(stamp, SimpleNamespace(volume=Decimal(0)), Decimal(0))]
    result = _quantity_diagnostics(observed, {"CONTRACTS": "0", "OPEN_INT": "0"}, 50)
    assert result["variants"]["regular_labels"] is None
    assert len(result["variants"]["including_1530_label"]["exact_volume_matches"]) == 2
    assert len(result["variants"]["including_1530_label"]["exact_oi_matches"]) == 3
    assert result["quantity_convention_verified"] is False
    with pytest.raises(ValueError):
        _quantity_diagnostics(observed, {"CONTRACTS": "-1", "OPEN_INT": "0"}, 50)


def test_spread_stress_replays_same_windows_without_mutating_baseline(tmp_path):
    path = tmp_path / "s.csv"
    baseline = evaluate_csv(path, [bar(i) for i in range(42)])
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    stressed = evaluate(path, "NIFTY", csv_sha256=pin, spread_stress=True)
    assert {k: v for k, v in stressed.items() if k != "spread_stress"} == baseline
    info = stressed["spread_stress"]
    assert info["spread_bps"] == [10, 50]
    assert info["observed_spread_verified"] is False
    assert info["same_trades_guaranteed"] is False
    assert info["strategy_promotion_authorized"] is False
    for variant in info["by_market"]["NIFTY"].values():
        assert variant["isolated_fold_accounts"] == baseline["markets"]["NIFTY"]["option_bar_model"]["isolated_fold_accounts"]
        assert variant["gross_inr"] == pytest.approx(variant["net_after_modeled_fees_inr"] + variant["modeled_costs_inr"])
        assert variant["realized_broker_pnl"] is None
    store = LearningStore(tmp_path / "m.db")
    assert persist_study(baseline, store) == 2
    assert persist_study(stressed, store) == 0


def test_spread_stress_preserves_risk_denial(tmp_path, monkeypatch):
    from nexus_titan.risk.authoritative_risk import AuthoritativeRiskEngine
    from nexus_titan.risk.portfolio_risk import PreTradeRiskResult
    path = tmp_path / "s.csv"
    evaluate_csv(path, [bar(i) for i in range(42)])
    monkeypatch.setattr(AuthoritativeRiskEngine, "size_and_validate",
                        lambda *a, **k: PreTradeRiskResult(False, 0, 0, 0, 0, "test veto"))
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    report = evaluate(path, "NIFTY", csv_sha256=pin, spread_stress=True)
    for row in report["spread_stress"]["by_market"]["NIFTY"].values():
        assert row["closed_trades"] == 0
        assert row["risk_rejections"] > 0
        assert row["net_after_modeled_fees_inr"] == 0
    assert report["broker_orders_transmitted"] == 0


def test_serial_capital_carries_cash_and_skips_overlapping_contracts(tmp_path):
    path = tmp_path / "s.csv"
    rows = [bar(i, side=side, day=day) for side in ("CE", "PE")
            for day in JAN_DAYS[:2] for i in range(42)]
    baseline = evaluate_csv(path, rows)
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    report = evaluate(path, "NIFTY", csv_sha256=pin, serial_capital=True)
    serial = report["serial_capital"]
    assert {k: v for k, v in report.items() if k != "serial_capital"} == baseline
    assert serial["candidate_windows"] == baseline["markets"]["NIFTY"]["option_bar_model"]["isolated_fold_accounts"]
    assert serial["skipped_windows"]["overlap"] > 0
    assert serial["evaluated_windows"] > 1
    records = serial["records"]
    assert records[0]["starting_cash_paise"] == 5_000_000
    for a, b in zip(records, records[1:]):
        assert a["ending_cash_paise"] == b["starting_cash_paise"]
        assert a["last_window_label"] < b["first_decision_label"]
    assert sum(r["net_paise"] for r in records) == serial["ending_cash_paise"] - 5_000_000
    assert serial["continuous_portfolio_risk_verified"] is False
    assert serial["broker_orders_transmitted"] == 0
    store = LearningStore(tmp_path / "m.db")
    assert persist_study(baseline, store) == 5
    assert persist_study(report, store) == 0


def test_serial_capital_window_boundary_loss_limits(monkeypatch):
    from types import SimpleNamespace
    from nexus_titan.research import fo_pilot
    contract = contracts("NIFTY")[0]
    windows = []
    for day in JAN_DAYS[:3]:
        for start in (0, 20):
            stamps = [SimpleNamespace(timestamp=datetime.combine(day, datetime.min.time(), IST)
                      .replace(hour=9, minute=15) + timedelta(minutes=start+i)) for i in range(12)]
            windows.append((contract, day, stamps))
    called = []
    def fake(c, day, window, fast, *, starting_capital):
        called.append(starting_capital)
        return {"net": -3000, "closed_trades": 1, "risk_rejections": 0, "fees": 20}
    monkeypatch.setattr(fo_pilot, "_option_fold", fake)
    report = fo_pilot._serial_capital(windows)
    assert called == [50000, 47000]
    assert report["ending_cash_paise"] == 4_400_000
    assert report["skipped_windows"]["daily_cash_loss"] == 1
    assert report["skipped_windows"]["peak_cash_loss"] == 3
    assert report["max_window_close_drawdown_bps_floor"] == 1200


def test_serial_capital_uses_existing_risk_veto(tmp_path, monkeypatch):
    from nexus_titan.risk.authoritative_risk import AuthoritativeRiskEngine
    from nexus_titan.risk.portfolio_risk import PreTradeRiskResult
    path = tmp_path / "s.csv"
    evaluate_csv(path, [bar(i) for i in range(42)])
    monkeypatch.setattr(AuthoritativeRiskEngine, "size_and_validate",
                        lambda *a, **k: PreTradeRiskResult(False, 0, 0, 0, 0, "test veto"))
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    serial = evaluate(path, "NIFTY", csv_sha256=pin, serial_capital=True)["serial_capital"]
    assert serial["evaluated_windows"] > 0 and serial["closed_trades"] == 0
    assert sum(r["risk_rejections"] for r in serial["records"]) > 0
    assert serial["starting_cash_paise"] == serial["ending_cash_paise"]
    assert serial["live_trading_authorized"] is False


def test_serial_capital_empty_window_is_not_trading_evidence(tmp_path):
    path = tmp_path / "s.csv"
    evaluate_csv(path, [bar(0)])
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    report = evaluate(path, "NIFTY", csv_sha256=pin, serial_capital=True)
    assert report["status"] == "INSUFFICIENT_COVERAGE"
    assert report["serial_capital"]["evaluated_windows"] == 0
    assert report["serial_capital"]["actual_fills_verified"] is False


def test_volume_stress_zero_volume_blocks_entries_without_memory_changes(tmp_path):
    path = tmp_path / "s.csv"
    baseline = evaluate_csv(path, [bar(i) | {"volume": 0} for i in range(42)])
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    report = evaluate(path, "NIFTY", csv_sha256=pin, volume_stress=True)
    assert {k: v for k, v in report.items() if k != "volume_stress"} == baseline
    stress = report["volume_stress"]
    assert stress["displayed_depth_verified"] is False
    assert stress["volume_units_verified"] is False
    assert stress["partial_fills_verified"] is False
    assert stress["exit_liquidity_constrained"] is False
    for row in stress["by_market"]["NIFTY"].values():
        assert row["closed_trades"] == 0
        assert row["volume_cap_rejections"] > 0
        assert row["net_after_modeled_fees_inr"] == 0
    store = LearningStore(tmp_path / "m.db")
    assert persist_study(baseline, store) == 2
    assert persist_study(report, store) == 0


def test_entry_volume_cap_uses_previous_completed_bar_and_whole_lots():
    from nexus_titan.research.backtest import run_backtest
    from nexus_titan.risk.authoritative_risk import AuthoritativeRiskEngine
    from unittest.mock import patch
    from types import SimpleNamespace
    bars = [{"open": 100, "high": 102, "low": 99, "close": 101, "volume": v}
            for v in (2500, 100000, 100000)]
    with patch.object(AuthoritativeRiskEngine, "size_and_validate",
                      return_value=SimpleNamespace(approved=True, quantity=200)):
        model = run_backtest(bars, instrument_type="OPTIONS", instrument_lot_size=50,
                             sizing_mode="capital_risk", signal=lambda i, visible: 1,
                             stop_loss_pct=5.0, entry_volume_cap_bps=500)
    assert model.total_trades == 1
    assert model.trade_log[0]["quantity"] == 100
    assert model.reduced_for_volume_cap_count == 1
    assert model.rejected_for_volume_cap_count == 0


def test_volume_cap_never_overrides_risk_denial(tmp_path, monkeypatch):
    from nexus_titan.risk.authoritative_risk import AuthoritativeRiskEngine
    from nexus_titan.risk.portfolio_risk import PreTradeRiskResult
    path = tmp_path / "s.csv"
    evaluate_csv(path, [bar(i) for i in range(42)])
    monkeypatch.setattr(AuthoritativeRiskEngine, "size_and_validate",
                        lambda *a, **k: PreTradeRiskResult(False, 0, 0, 0, 0, "test veto"))
    pin = hashlib.sha256(path.read_bytes()).hexdigest()
    for row in evaluate(path, "NIFTY", csv_sha256=pin, volume_stress=True)["volume_stress"]["by_market"]["NIFTY"].values():
        assert row["risk_rejections"] > 0
        assert row["volume_cap_rejections"] == row["volume_cap_reductions"] == 0
        assert row["closed_trades"] == 0


@pytest.mark.parametrize("cap", [True, 0, 10001, 1.5])
def test_invalid_volume_cap_rejected(cap):
    from nexus_titan.research.backtest import run_backtest
    with pytest.raises(ValueError, match="Volume cap"):
        run_backtest([], instrument_type="OPTIONS", sizing_mode="capital_risk",
                     entry_volume_cap_bps=cap)
