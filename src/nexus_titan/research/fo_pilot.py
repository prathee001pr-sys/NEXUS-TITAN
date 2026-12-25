"""Contract-separated, gap-aware evaluation of observed historical minute labels."""

from collections import defaultdict
from datetime import timedelta
from itertools import groupby
import json
from random import Random
from decimal import Decimal, Context, localcontext

from nexus_titan.research.backtest import run_backtest
from nexus_titan.cost.charges import IndianCostConfig

from nexus_titan.research.fo_regime_review import (
    _digest as digest,
    compare_regime_candidate,
    proposals_for_regimes,
)
from nexus_titan.data.fo_pilot import JAN_DAYS, NSE_DAY, read_pilot
from nexus_titan.research.stage60_purged_oos import (
    REGIME_NAMES,
    Stage60ResearchConfig,
    classify_origin_regime,
    score_directional_folds,
    summarize_regime_counts,
)

PROFILE = Stage60ResearchConfig()
FIELDS = ("candidate_labels", "directional_predictions", "correct_directions")
MINUTE = timedelta(minutes=1)
SPREAD_STRESS_BPS = (10, 50)
VOLUME_STRESS_BPS = (100, 500)


def _option_fold(contract, day, rows, fast, *, spread_bps=0, starting_capital=50000, entry_volume_cap_bps=None, excursions=None):
    # Each fold is a fully funded long-premium model; default is isolated cash.
    # First four bars provide MA context; first decision is on the fifth close.
    historical = day in JAN_DAYS
    if not historical and day != NSE_DAY:
        raise ValueError("No dated cost or lot assumptions for this session")
    lot = (
        (50 if contract.market == "NIFTY" else 25)
        if historical
        else (75 if contract.market == "NIFTY" else 15)
    )
    costs = IndianCostConfig(
        version="JAN2023-pilot" if historical else "DEC2024-pilot",
        effective_date="2023-01-16" if historical else "2024-12-30",
        option_brokerage_flat=20.0,
        stt_options_sell_pct=0.05 if historical else 0.1,
        exchange_turnover_options_pct=0.053 if historical else 0.03503,
        gst_pct=18.0,
        sebi_per_crore=10.0,
        stamp_duty_options_pct=0.003,
    )
    bars = [
        dict(
            timestamp=r.timestamp.isoformat(),
            **{
                k: float(getattr(r, k))
                for k in ("open", "high", "low", "close", "volume")
            },
        )
        for r in rows
    ]

    def signal(i, visible):
        prices = [Decimal(str(bar["close"])) for bar in visible[i - 4 : i + 1]]
        delta = sum(prices[-fast:]) * 5 - sum(prices) * fast
        return (delta > 0) - (delta < 0)

    result = run_backtest(
        bars,
        starting_capital=starting_capital,
        signal=signal,
        warmup_bars=4,
        instrument_symbol=contract.market,
        instrument_type="OPTIONS",
        instrument_lot_size=lot,
        sizing_mode="capital_risk",
        stop_loss_pct=5.0,
        use_indian_statutory_costs=True,
        statutory_cost_config=costs,
        spread_bps=spread_bps,
        entry_volume_cap_bps=entry_volume_cap_bps,
    )
    if abs(result.ending_capital - starting_capital - result.net_profit) > 0.005 or abs(
        sum(t["pnl"] for t in result.trade_log) - result.net_profit
    ) > 0.0051 * max(1, result.total_trades):
        raise ValueError("Unreconciled model fold")
    report = dict(
        closed_trades=result.total_trades,
        winning=result.winning_trades,
        risk_rejections=result.rejected_for_risk_count,
        fees=round(result.total_fees, 2),
        net=round(result.net_profit, 2),
        gross=round(result.net_profit + result.total_fees, 2),
        max_drawdown_pct=round(result.max_drawdown_percent, 4),
        exposure_pct=result.average_exposure_percent,
        trade_net=[t["pnl"] for t in result.trade_log],
    )
    if excursions is not None:
        for trade in result.trade_log:
            excursions.append(_trade_excursion(rows, trade))
    if entry_volume_cap_bps is not None:
        report["volume_cap_rejections"] = result.rejected_for_volume_cap_count
        report["volume_cap_reductions"] = result.reduced_for_volume_cap_count
    return report


def _trade_excursion(rows, trade):
    """Long premium excursions from fully held bars and modeled endpoints only."""
    start, end = trade["entry_index"], trade["exit_index"]
    if trade["side"] != "LONG" or not 0 <= start <= end < len(rows):
        raise ValueError("Invalid long-option trade interval")
    entry, exit_price = (Decimal(str(trade[k])) for k in ("entry_price", "exit_price"))
    # Next-open and stop exits cannot use subsequent extremes from the exit bar.
    final_close = trade["exit_reason"] == "FINAL_CLOSE"
    held = rows[start:end + int(final_close)]
    low = min([entry, exit_price] + [bar.low for bar in held])
    high = max([entry, exit_price] + [bar.high for bar in held])
    return {"mae_bps": float((entry-low)*10000/entry), "mfe_bps": float((high-entry)*10000/entry),
            "full_bars": len(held), "exit_bar_included": final_close}


def _model_summary(folds):
    trade_net = [v for f in folds for v in f["trade_net"]]
    n = len(trade_net)
    fees = round(sum(f["fees"] for f in folds), 2)
    net = round(sum(f["net"] for f in folds), 2)
    gain, loss = sum(v for v in trade_net if v > 0), -sum(v for v in trade_net if v < 0)
    streak = max(
        (
            sum(1 for _ in g)
            for f in folds
            for bad, g in groupby(f["trade_net"], key=lambda x: x < 0)
            if bad
        ),
        default=0,
    )
    return dict(
        isolated_fold_accounts=len(folds),
        closed_trades=n,
        gross_inr=round(net + fees, 2) if folds else None,
        modeled_costs_inr=fees if folds else None,
        net_after_modeled_fees_inr=net if folds else None,
        risk_rejections=sum(f["risk_rejections"] for f in folds),
        profit_factor=gain / loss if loss else None,
        expectancy_inr=net / n if n else None,
        win_rate=sum(f["winning"] for f in folds) / n if n else None,
        worst_fold_drawdown_pct=max(
            (f["max_drawdown_pct"] for f in folds), default=None
        ),
        worst_within_fold_losing_streak=streak if n else None,
        mean_fold_exposure_pct=sum(f["exposure_pct"] for f in folds) / len(folds)
        if folds
        else None,
        net_if_fees_doubled_same_trades_inr=round(net - fees, 2) if folds else None,
        realized_broker_pnl=None,
    )


def _robustness(sessions):
    """Resample whole observed days, retaining CE/PE and fold dependence within each day."""
    daily = defaultdict(int)
    alternate = 0
    for session in sessions:
        for fold in session["option_model_folds"]:
            daily[session["date"]] += round(fold["net"] * 100)
            alternate += round(fold["fast_2_net_same_window_inr"] * 100)
    output = dict(
        scored_days=len(daily),
        fast_2_slow_5_net_inr=alternate / 100 if daily else None,
        fast_3_slow_5_net_inr=sum(daily.values()) / 100 if daily else None,
        bootstrap=None,
    )
    if len(daily) >= 8:
        rng = Random(197)
        days = [daily[d] for d in sorted(daily)]
        totals = sorted(sum(rng.choice(days) for _ in days) for _ in range(1000))
        output["bootstrap"] = dict(
            draws=1000,
            seed=197,
            p05_sum_inr=totals[49] / 100,
            p95_sum_inr=totals[949] / 100,
            independent_validation=False,
        )
    return output


def _session(contract, day, observed, *, stress_folds=None, serial_windows=None, volume_folds=None, excursions=None):
    series = sorted(observed, key=lambda item: item[0].timestamp)
    regimes = {k: dict.fromkeys(FIELDS, 0) for k in REGIME_NAMES}
    model_folds = []
    folds = prior_correct = labels = 0
    # Reset history and embargo at every missing minute and at session boundaries.
    runs = groupby(
        enumerate(series), key=lambda pair: pair[1][0].timestamp - pair[0] * MINUTE
    )
    for _, items in runs:
        rows = tuple(pair[1][0] for pair in items)
        if (
            len(rows)
            < PROFILE.initial_train_bars + PROFILE.embargo_bars + PROFILE.holdout_bars
        ):
            continue
        indexes = {r.timestamp: i for i, r in enumerate(rows)}
        for fold in score_directional_folds(rows, PROFILE):
            folds += 1
            labels += fold.candidate_label_count
            if contract.side != "FUT":
                first, last = (
                    indexes[fold.holdout_first_at],
                    indexes[fold.holdout_last_at],
                )
                window = rows[first - 4 : last + 1]
                if serial_windows is not None:
                    serial_windows.append((contract, day, window))
                baseline = _option_fold(contract, day, window, fast=3, excursions=excursions)
                sensitivity = _option_fold(contract, day, window, fast=2)
                baseline["fast_2_net_same_window_inr"] = sensitivity["net"]
                model_folds.append(baseline)
                if volume_folds is not None:
                    for bps in VOLUME_STRESS_BPS:
                        volume_folds[bps].append(_option_fold(contract, day, window, fast=3, entry_volume_cap_bps=bps))
                if stress_folds is not None:
                    for bps in SPREAD_STRESS_BPS:
                        stress_folds[bps].append(_option_fold(contract, day, window, fast=3, spread_bps=bps))
            signals = {o.origin_at: o for o in fold.observations}
            for i in range(
                indexes[fold.holdout_first_at], indexes[fold.holdout_last_at]
            ):
                regime = classify_origin_regime([r.close for r in rows[i - 4 : i + 1]])
                counts = regimes[regime]
                counts["candidate_labels"] += 1
                if (signal := signals.get(rows[i].timestamp)) is not None:
                    counts["directional_predictions"] += 1
                    counts["correct_directions"] += int(signal.correct)
                    previous = rows[i].close - rows[i - 1].close
                    prior_correct += int(
                        previous != 0
                        and (1 if previous > 0 else -1)
                        == signal.actual_next_close_direction
                    )
    fingerprint = digest(
        [
            [
                r.timestamp.isoformat(),
                *[
                    str(n.normalize())
                    for n in (r.open, r.high, r.low, r.close, r.volume)
                ],
                None if oi is None else str(oi.normalize()),
            ]
            for r, oi in series
        ]
    )
    return dict(
        contract=contract.name,
        market=contract.market,
        date=day.isoformat(),
        observed_minutes=len(series),
        unavailable_minutes=375 - len(series),
        option_model_folds=model_folds,
        normalized_sha256=fingerprint,
        folds=folds,
        candidate_labels=labels,
        persistence_correct=prior_correct,
        by_regime=summarize_regime_counts([regimes]),
    )


def _serial_capital(windows):
    """Retrospective nonoverlapping window scheduler with carried cash.

    Selection is based on available complete historical windows, not a live
    causal scheduler. Boundaries have no open positions; inner risk is unchanged.
    """
    if len(windows) > 5000:
        raise ValueError("serial window budget exceeded")
    ordered = sorted(windows, key=lambda w: (w[2][4].timestamp, w[0].name, w[2][-1].timestamp))
    cash = peak = day_open = 5_000_000  # paise, one model account
    last_end = None
    current_day = None
    blocked = False
    records = []
    skipped = {"overlap": 0, "daily_cash_loss": 0, "peak_cash_loss": 0, "depleted": 0}
    max_dd_bps = 0
    for contract, day, window in ordered:
        first, last = window[4].timestamp, window[-1].timestamp
        if first.date() != day or last.date() != day or last <= first:
            raise ValueError("invalid serial window")
        if current_day != day:
            current_day, day_open = day, cash
        if last_end is not None and first <= last_end:
            skipped["overlap"] += 1
            continue
        if cash <= 0:
            skipped["depleted"] += 1
            continue
        if blocked:
            skipped["peak_cash_loss"] += 1
            continue
        if (day_open - cash) * 100 >= day_open * 3:
            skipped["daily_cash_loss"] += 1
            continue
        fold = _option_fold(contract, day, window, fast=3, starting_capital=cash / 100)
        net_paise = round(fold["net"] * 100)
        ending = cash + net_paise
        if ending < 0:
            raise ValueError("negative fully funded model cash")
        records.append({
            "contract": contract.name, "day": day.isoformat(),
            "first_decision_label": first.isoformat(), "last_window_label": last.isoformat(),
            "starting_cash_paise": cash, "net_paise": net_paise, "ending_cash_paise": ending,
            "closed_trades": fold["closed_trades"], "risk_rejections": fold["risk_rejections"],
            "modeled_fees_paise": round(fold["fees"] * 100),
        })
        cash, last_end = ending, last
        peak = max(peak, cash)
        max_dd_bps = max(max_dd_bps, (peak - cash) * 10000 // peak)
        blocked = (peak - cash) * 100 >= peak * 10
    if sum(r["net_paise"] for r in records) != cash - 5_000_000:
        raise ValueError("serial cash reconciliation failed")
    if len(records) + sum(skipped.values()) != len(windows):
        raise ValueError("serial coverage reconciliation failed")
    return {
        "schema": "titan.fo.pilot-serial-capital.v1",
        "scope": "RETROSPECTIVE_NONOVERLAPPING_OPTION_WINDOWS",
        "starting_cash_paise": 5_000_000, "ending_cash_paise": cash,
        "net_paise": cash - 5_000_000, "candidate_windows": len(windows),
        "evaluated_windows": len(records), "skipped_windows": skipped,
        "closed_trades": sum(r["closed_trades"] for r in records),
        "modeled_fees_paise": sum(r["modeled_fees_paise"] for r in records),
        "max_window_close_drawdown_bps_floor": max_dd_bps,
        "records": records, "daily_cash_loss_limit_pct": 3,
        "peak_cash_loss_limit_pct": 10,
        "live_causal_scheduler_verified": False,
        "continuous_portfolio_risk_verified": False,
        "actual_fills_verified": False,
        "strategy_promotion_authorized": False,
        "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }


def evaluate(path, profile, *, csv_sha256=None, spread_stress=False, serial_capital=False, volume_stress=False, excursion_review=False):
    if any(type(flag) is not bool for flag in (spread_stress, serial_capital, volume_stress, excursion_review)):
        raise ValueError("optional research diagnostics require explicit booleans")
    contracts, bars, stats, pin = read_pilot(path, profile, csv_sha256=csv_sha256)
    days = (NSE_DAY,) if profile == "nse-trades" else JAN_DAYS
    grouped = defaultdict(list)
    for (contract, minute), observation in bars.items():
        grouped[contract, minute.date()].append(observation)
    stress = {market: {bps: [] for bps in SPREAD_STRESS_BPS}
              for market in sorted({c.market for c in contracts})} if spread_stress else None
    volume = {market: {bps: [] for bps in VOLUME_STRESS_BPS}
              for market in sorted({c.market for c in contracts})} if volume_stress else None
    excursions = defaultdict(list) if excursion_review else None
    windows = [] if serial_capital else None
    with localcontext(Context(prec=40)):
        sessions = [_session(c, d, grouped[c, d], stress_folds=stress[c.market] if stress is not None else None,
                             serial_windows=windows, excursions=excursions[c.market] if excursion_review else None, volume_folds=volume[c.market] if volume is not None else None)
                    for c in contracts for d in days]
        serial = _serial_capital(windows) if windows is not None else None
    markets = {}
    for market in sorted({c.market for c in contracts}):
        subset = [s for s in sessions if s["market"] == market]
        regimes = summarize_regime_counts([s["by_regime"] for s in subset])
        counts = {k: sum(r[k] for r in regimes.values()) for k in FIELDS}
        n = counts["directional_predictions"]
        model = _model_summary([f for s in subset for f in s["option_model_folds"]])
        markets[market] = {
            "option_bar_model": model,
            "sensitivity_and_day_resampling": _robustness(subset),
            **counts,
            "correct_rate": counts["correct_directions"] / n if n else None,
            "persistence_correct": sum(s["persistence_correct"] for s in subset),
            "scored_contract_sessions": sum(bool(s["folds"]) for s in subset),
            "expected_contract_sessions": len(subset),
            "by_regime": regimes,
        }
    review = {
        "status": "ONE_SESSION_ONLY",
        "comparisons": [],
        "independent_validation_verified": False,
    }
    if profile != "nse-trades":
        cutoff = JAN_DAYS[3].isoformat()
        discovery = [s for s in sessions if s["date"] <= cutoff]
        later = [s for s in sessions if s["date"] > cutoff]
        if all(s["folds"] for s in discovery + later):
            counts = summarize_regime_counts([s["by_regime"] for s in discovery])
            disc_pin = digest([s["normalized_sha256"] for s in discovery])
            proposals, tasks = proposals_for_regimes(profile, counts, disc_pin, cutoff)
            valid = summarize_regime_counts([s["by_regime"] for s in later])
            review = dict(
                status="RETROSPECTIVE_LATER_DATES_SAME_SOURCE",
                discovery_end=cutoff,
                validation_start=min(s["date"] for s in later),
                discovery_sha256=disc_pin,
                validation_sha256=digest([s["normalized_sha256"] for s in later]),
                hypotheses=proposals,
                data_tasks=tasks,
                comparisons=[
                    compare_regime_candidate(item, valid) for item in proposals
                ],
                independent_validation_verified=False,
                independent_registration_time_verified=False,
            )
        else:
            review["status"] = "INCOMPLETE_COHORT"
    report = dict(
        schema="titan.fo.contract-minute-pilot.v1",
        profile=profile,
        source_kind="OPERATOR_CSV"
        if csv_sha256
        else (
            "NSE_SAMPLE_TRADE_PRINTS"
            if profile == "nse-trades"
            else "PUBLISHER_PARQUET"
        ),
        status="SCORED"
        if any(s["folds"] for s in sessions)
        else "INSUFFICIENT_COVERAGE",
        source_sha256=pin,
        evolve_review=review,
        intake=stats,
        sessions=sessions,
        markets=markets,
        model_scope="Retrospective isolated 50000 INR long-option accounts per holdout. Next-open and 5% OHLC stop model, no observed fills, spread, latency, queue or partial executions. Sum of fold P&Ls is not a shared portfolio return.",
        research_rule="Stage60 fixed 3/5 MA; 12 initial, 2 embargo, 8 holdout, max 3 folds per uninterrupted run",
        independent_validation_verified=False,
        historical_pnl=None,
        fills_verified=False,
        model_trained=False,
        strategy_promotion_authorized=False,
        live_trading_authorized=False,
        paper_order_authorized=False,
        broker_orders_transmitted=0,
    )
    if stress is not None:
        report["spread_stress"] = {
            "schema": "titan.fo.pilot-spread-stress.v1",
            "scope": "HYPOTHETICAL_FULL_SPREAD_BPS_SAME_WINDOWS_RERUN",
            "spread_bps": list(SPREAD_STRESS_BPS),
            "by_market": {market: {str(bps): _model_summary(folds) for bps, folds in variants.items()}
                          for market, variants in stress.items()},
            "observed_spread_verified": False,
            "actual_slippage_verified": False,
            "same_trades_guaranteed": False,
            "strategy_promotion_authorized": False,
        }
    if volume is not None:
        report["volume_stress"] = {
            "schema": "titan.fo.entry-volume-stress.v1",
            "scope": "HYPOTHETICAL_PREVIOUS_COMPLETED_BAR_ENTRY_CAP_ONLY",
            "entry_cap_bps": list(VOLUME_STRESS_BPS),
            "by_market": {market: {str(bps): {**_model_summary(folds),
                "volume_cap_rejections": sum(f["volume_cap_rejections"] for f in folds),
                "volume_cap_reductions": sum(f["volume_cap_reductions"] for f in folds)}
                for bps, folds in variants.items()} for market, variants in volume.items()},
            "raw_volume_units_assumed": True,
            "volume_units_verified": False, "displayed_depth_verified": False,
            "partial_fills_verified": False, "exit_liquidity_constrained": False,
            "strategy_promotion_authorized": False, "live_trading_authorized": False,
            "broker_orders_transmitted": 0,
        }
    if excursions is not None:
        report["excursion_review"] = {
            "scope": "LONG_OPTION_MODEL_COMPLETED_BARS_AND_MODELED_ENDPOINTS",
            "unknown_intrabar_path": True, "observed_fills": False,
            "by_market": {market: {
                "closed_trades": len(trades), "with_full_bars": sum(t["full_bars"] > 0 for t in trades),
                "mean_mae_lower_bound_bps": sum(t["mae_bps"] for t in trades)/len(trades) if trades else None,
                "mean_mfe_lower_bound_bps": sum(t["mfe_bps"] for t in trades)/len(trades) if trades else None,
            } for market, trades in excursions.items()}}
    if serial is not None:
        report["serial_capital"] = serial
    return report


def persist_study(report, store):
    """Called only with freshly evaluated evidence. One observation per contract/day/profile."""
    from datetime import datetime, timezone
    from nexus_titan.self_improvement.engine import LearningRecord

    now = datetime.now(timezone.utc).isoformat()
    rows = []
    for session in report["sessions"]:
        if not session["observed_minutes"]:
            continue
        identity = digest(
            [
                report["schema"],
                report["source_kind"],
                session["contract"],
                session["date"],
            ]
        )
        rows.append(
            LearningRecord(
                identity,
                "fo-historical-directional",
                json.dumps(session, sort_keys=True, separators=(",", ":")),
                session["normalized_sha256"],
                now,
                0.0,
                "Retrospective minute-label diagnostic; independent validation and profitability unverified.",
                ("research-only", "historical", "no-promotion"),
            )
        )
    review = report["evolve_review"]
    if review["status"] == "RETROSPECTIVE_LATER_DATES_SAME_SOURCE":
        identity = digest(
            [
                report["schema"],
                report["source_kind"],
                report["profile"],
                "later-date-review",
                review["discovery_end"],
            ]
        )
        rows.append(
            LearningRecord(
                identity,
                "fo-historical-candidate-review",
                json.dumps(review, sort_keys=True, separators=(",", ":")),
                digest(review),
                now,
                0.0,
                "Unregistered retrospective comparison. Candidate approval is unavailable.",
                ("research-only", "candidate-history", "no-promotion"),
            )
        )
    if rows:
        members = sorted((r.learning_id, r.source) for r in rows)
        identity = digest(
            [
                report["schema"],
                report["profile"],
                report["source_kind"],
                report["source_sha256"],
            ]
        )
        rows.append(
            LearningRecord(
                identity,
                "fo-historical-source-version",
                json.dumps(members, separators=(",", ":")),
                report["source_sha256"],
                now,
                0.0,
                "Source version lineage. Re-reading or re-encoding observations is not independent validation.",
                ("research-only", "provenance"),
            )
        )
    return store.add_learnings_once(rows)
