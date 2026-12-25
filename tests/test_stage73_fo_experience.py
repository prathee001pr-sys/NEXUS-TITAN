"""Stage73 synthetic evidence tests: no actual F&O data, model fit or orders."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from nexus_titan.derivatives.options_engine import calculate_option_greeks
from nexus_titan.derivatives.stage72_expiry_iv_research import (
    Stage72OptionResearchRow, Stage72OptionsResearchReport,
)
from nexus_titan.evolve.stage73_fo_experience import (
    Stage73Blocked, Stage73FOExperienceMemory,
)

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
START = datetime(2026, 11, 2, 9, 16, tzinfo=IST)
EXPIRY = datetime(2026, 11, 5, 15, 30, tzinfo=IST)


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def stage72(i, underlying="NIFTY"):
    when = START + timedelta(minutes=10*i)
    row = Stage72OptionResearchRow(
        strike=24000, option_type="CE", bid=300, ask=301, midpoint=300.5,
        spread_bps=33.28, iv_bid=.18, iv_mid=.2, iv_ask=.22,
        model_greeks_at_mid=calculate_option_greeks(24000, 24000, 3, .2),
    )
    return Stage72OptionsResearchReport(
        underlying=underlying, symbol=underlying+"OPT",
        observation_time=when, declared_expiry_cutoff=EXPIRY,
        time_to_expiry_days=3,
        source_option_sha256=sha(f"option{i}"),
        source_alignment_sha256=sha(f"alignment{i}"),
        risk_free_rate_assumption=.06, dividend_yield_assumption=0,
        rows=(row,), research_output_sha256=sha(f"stage72{i}"),
    )


def add(memory, i, model, probability, *, report=None, regime="TREND"):
    r = report or stage72(i)
    return memory.add_forecast(
        r, episode_id=f"event{i}", model_id=model, probability_up=probability,
        regime=regime, predicted_at=r.observation_time,
        horizon_at=r.observation_time + timedelta(minutes=5),
        model_training_cutoff=r.observation_time - timedelta(days=1),
    )


def resolve(memory, i, up=True, *, when=None):
    return memory.record_outcome(
        episode_id=f"event{i}", up=up,
        resolved_at=when or START + timedelta(minutes=10*i+6),
        declared_label_sha256=sha(f"label{i}"),
    )


def test_challenger_improved_paired_brier_but_no_strategy_promotion():
    m = Stage73FOExperienceMemory()
    for i in range(4):
        add(m, i, "A", .5)
        add(m, i, "B", .9)
        resolve(m, i, True)
    result = m.compare(champion="A", challenger="B", min_paired_samples=4)
    assert m.verify_local_integrity()
    assert result.paired_count == 4 and result.unpaired_count == 0
    assert result.champion_paired_brier == pytest.approx(.25)
    assert result.challenger_paired_brier == pytest.approx(.01)
    assert result.challenger_minus_champion_brier == pytest.approx(-.24)
    assert result.lower_challenger_brier_observed
    assert result.research_review_suggested
    assert result.challenger_calibration.sample_count == 4
    assert result.regime_scores
    assert len(result.review_sha256) == 64
    for flag in (
        "independent_exchange_data_verified", "independently_verified_outcomes",
        "real_oos_protocol_verified", "option_trade_pnl_verified",
        "model_weights_updated", "strategy_promotion_authorized",
        "paper_order_authorized", "live_trading_enabled",
    ):
        assert getattr(result, flag) is False
    assert result.broker_orders_transmitted == 0
    assert result.verdict.endswith("NO_GO")
    assert m.compare(champion="A", challenger="B", min_paired_samples=4) == result


def test_insufficient_and_unpaired_evidence_do_not_suggest_review():
    m = Stage73FOExperienceMemory()
    add(m, 0, "A", .5)
    add(m, 0, "B", .9)
    resolve(m, 0)
    result = m.compare(champion="A", challenger="B")
    assert result.lower_challenger_brier_observed
    assert not result.research_review_suggested
    add(m, 1, "A", .6)
    resolve(m, 1)
    result = m.compare(champion="A", challenger="B", min_paired_samples=2)
    assert result.unpaired_count == 1
    assert not result.research_review_suggested


def test_duplicated_forecasts_outcomes_and_forecast_after_label_fail_closed():
    m = Stage73FOExperienceMemory()
    add(m, 0, "A", .5)
    with pytest.raises(Stage73Blocked, match="Duplicate"):
        add(m, 0, "A", .6)
    resolve(m, 0)
    with pytest.raises(Stage73Blocked, match="replay"):
        resolve(m, 0)
    with pytest.raises(Stage73Blocked, match="resolved"):
        add(m, 0, "B", .8)


def test_one_episode_must_use_same_data_regime_and_horizon():
    m = Stage73FOExperienceMemory()
    add(m, 0, "A", .5)
    with pytest.raises(Stage73Blocked, match="differing episode inputs"):
        add(m, 0, "B", .7, regime="RANGE")
    with pytest.raises(Stage73Blocked, match="differing episode inputs"):
        add(m, 0, "B", .7, report=replace(stage72(0), research_output_sha256=sha("other")))
    with pytest.raises(Stage73Blocked, match="differing episode inputs"):
        m.add_forecast(
            stage72(0), episode_id="event0", model_id="B", probability_up=.7,
            regime="TREND", predicted_at=START,
            horizon_at=START + timedelta(minutes=6),
            model_training_cutoff=START - timedelta(days=1),
        )


def test_future_knowledge_and_stale_features_denied():
    m = Stage73FOExperienceMemory()
    r = stage72(0)
    for predicted, trained in (
        (START, START + timedelta(minutes=1)),
        (START + timedelta(minutes=3), START - timedelta(days=1)),
    ):
        with pytest.raises(Stage73Blocked, match="Future knowledge"):
            m.add_forecast(
                r, episode_id="event0", model_id="A", probability_up=.7,
                regime="TREND", predicted_at=predicted,
                horizon_at=START + timedelta(minutes=5),
                model_training_cutoff=trained,
            )


def test_outcome_before_horizon_or_after_expiry_denied():
    m = Stage73FOExperienceMemory()
    add(m, 0, "A", .5)
    for t in (START + timedelta(minutes=4), EXPIRY + timedelta(seconds=1)):
        with pytest.raises(Stage73Blocked, match="Outcome before horizon"):
            resolve(m, 0, when=t)


@pytest.mark.parametrize("bad", [-0.01, 1.01, True, float("nan"), float("inf")])
def test_invalid_probability_rejected(bad):
    with pytest.raises(Stage73Blocked, match="Probability"):
        add(Stage73FOExperienceMemory(), 0, "A", bad)


def test_no_label_before_forecast_and_no_nonbinary_labels():
    m = Stage73FOExperienceMemory()
    with pytest.raises(Stage73Blocked, match="precede"):
        resolve(m, 0)
    add(m, 0, "A", .5)
    with pytest.raises(Stage73Blocked, match="bool"):
        resolve(m, 0, 1)


def test_forged_approval_and_bad_hash_rejected():
    m = Stage73FOExperienceMemory()
    r = stage72(0)
    for fake in (
        replace(r, live_trading_enabled=True),
        replace(r, strategy_promotion_authorized=True),
        replace(r, research_output_sha256="NOT_A_HASH"),
    ):
        with pytest.raises(Stage73Blocked):
            add(m, 0, "A", .5, report=fake)


def test_tampering_detected_without_claiming_external_signature():
    m = Stage73FOExperienceMemory()
    original = add(m, 0, "A", .5)
    assert m.verify_local_integrity()
    m._forecasts[("event0", "A")] = replace(original, probability_up=.95)
    assert m.verify_local_integrity() is False
    with pytest.raises(Stage73Blocked, match="integrity"):
        m.compare(champion="A", challenger="B")


def test_pending_outcomes_have_no_performance_claim():
    m = Stage73FOExperienceMemory()
    add(m, 0, "A", .5)
    add(m, 0, "B", .9)
    result = m.compare(champion="A", challenger="B")
    assert result.unresolved_count == 1
    assert result.paired_count == 0
    assert result.champion_paired_brier is None
    assert result.research_review_suggested is False


def test_empty_memory_safe_and_local_journal_deterministic():
    m = Stage73FOExperienceMemory()
    assert m.verify_local_integrity()
    report = m.compare(champion="A", challenger="B")
    assert report.paired_count == 0
    assert report.journal_head_sha256 == "0"*64
    assert not report.live_trading_enabled


def test_invalid_budget_and_model_ids_rejected():
    for v in (True, 0, 20001):
        with pytest.raises(Stage73Blocked, match="budget"):
            Stage73FOExperienceMemory(max_forecasts=v)
    with pytest.raises(Stage73Blocked, match="Distinct"):
        Stage73FOExperienceMemory().compare(champion="A", challenger="A")


def test_offline_smoke_proves_no_model_updates_or_orders():
    p = subprocess.run(
        [sys.executable, str(ROOT / "scripts/run_stage73_fo_evolve_smoke.py")],
        cwd=ROOT, text=True, capture_output=True, check=False,
    )
    assert p.returncode == 0, p.stderr
    d = json.loads(p.stdout)
    assert d["verdict"] == "STAGE73_RESEARCH_ONLY_NO_GO"
    assert d["model_weights_updated"] is False
    assert d["broker_orders_transmitted"] == 0
    assert d["live_trading_enabled"] is False


def drift_fixture(*, degrade=False, shift=False, pending=False, mixed_cutoff=False):
    memory = Stage73FOExperienceMemory()
    expiry = START + timedelta(days=8)
    for day in range(6):
        for i in range(12):
            stamp = START + timedelta(days=day, minutes=10*i)
            key = f"d{day}-{i}"
            report = replace(stage72(0), observation_time=stamp, declared_expiry_cutoff=expiry,
                             research_output_sha256=sha(key), source_alignment_sha256=sha("alignment"+key))
            memory.add_forecast(report, episode_id=key, model_id="frozen", probability_up=.8,
                                regime="RANGE" if shift and day >= 3 else "TREND",
                                predicted_at=stamp, horizon_at=stamp+timedelta(minutes=5),
                                model_training_cutoff=START-timedelta(days=2 if mixed_cutoff and day >= 3 else 1))
            if not (pending and day >= 3 and i < 4):
                memory.record_outcome(episode_id=key, up=not (degrade and day >= 3),
                                      resolved_at=stamp+timedelta(minutes=6), declared_label_sha256=sha("label"+key))
    return memory


def drift_args():
    return dict(model_id="frozen", underlying="NIFTY", reference_start=START,
                reference_end=START+timedelta(days=3), recent_start=START+timedelta(days=3),
                as_of=START+timedelta(days=6))


@pytest.mark.parametrize("degrade,shift,expected", [
    (False, False, "NO_THRESHOLD_TRIGGERED"), (False, True, "DISTRIBUTION_SHIFT_REVIEW"),
    (True, True, "RECALIBRATION_RESEARCH_SUGGESTED"),
])
def test_drift_uses_frozen_chronological_windows(degrade, shift, expected):
    report = drift_fixture(degrade=degrade, shift=shift).review_drift(**drift_args())
    assert report["disposition"] == expected
    assert report["reference"]["resolved"] == report["recent"]["resolved"] == 36
    assert report["reference"]["trading_dates"] == report["recent"]["trading_dates"] == 3
    assert not report["model_weights_updated"] and not report["strategy_promotion_authorized"]
    if degrade:
        assert report["changes"]["brier_increase"] == pytest.approx(.6)
        assert report["retraining_proposal"]["requires_new_untouched_validation"]
        assert not report["retraining_proposal"]["automatic_training_authorized"]
    else:
        assert report["retraining_proposal"] is None


def test_drift_pending_coverage_and_changed_model_reject():
    report = drift_fixture(pending=True).review_drift(**drift_args())
    assert report["disposition"] == "INSUFFICIENT_EVIDENCE"
    assert report["recent"]["unresolved"] == 12 and not report["triggers"]
    with pytest.raises(Stage73Blocked, match="frozen"):
        drift_fixture(mixed_cutoff=True).review_drift(**drift_args())


def test_drift_checkpoint_restart_and_late_label_asof(tmp_path):
    from nexus_titan.self_improvement.engine import LearningStore
    memory = drift_fixture(pending=True)
    path = tmp_path/"drift.sqlite"
    args = drift_args()
    first = memory.review_drift(**args, store=LearningStore(path))
    assert first["added"] == 1
    memory.record_outcome(episode_id="d3-0", up=False,
                          resolved_at=START+timedelta(days=7), declared_label_sha256=sha("late"))
    replay = memory.review_drift(**args, store=LearningStore(path))
    assert replay["added"] == 0 and first["review_id"] == replay["review_id"]
    assert replay["review_sha256"] == first["review_sha256"]
    assert len(LearningStore(path).list_learnings(topic="fo-adaptive-drift-review")) == 1
    assert not replay["paper_order_authorized"] and not replay["live_trading_authorized"]


def test_drift_excludes_overlapping_forecast_without_using_label():
    memory = drift_fixture()
    stamp = START+timedelta(days=3, minutes=1)
    r = replace(stage72(0), observation_time=stamp, declared_expiry_cutoff=START+timedelta(days=8))
    memory.add_forecast(r, episode_id="overlap", model_id="frozen", probability_up=.99, regime="TREND",
                        predicted_at=stamp, horizon_at=stamp+timedelta(minutes=5),
                        model_training_cutoff=START-timedelta(days=1))
    memory.record_outcome(episode_id="overlap", up=False, resolved_at=stamp+timedelta(minutes=6),
                          declared_label_sha256=sha("overlap"))
    report = memory.review_drift(**drift_args())
    assert report["recent"]["overlap_excluded"] == 1
    assert report["recent"]["resolved"] == 36
    assert report["disposition"] == "NO_THRESHOLD_TRIGGERED"


def test_invalid_drift_windows_and_journal_tamper():
    memory = drift_fixture()
    with pytest.raises(Stage73Blocked, match="chronological"):
        memory.review_drift(**(drift_args() | {"recent_start": START}))
    memory._journal.pop()
    with pytest.raises(Stage73Blocked, match="integrity"):
        memory.review_drift(**drift_args())


def test_walk_forward_blend_uses_only_available_labels_and_reports_degradation():
    memory = Stage73FOExperienceMemory()
    for i in range(5):
        add(memory, i, "A", 1)
        add(memory, i, "B", 0)
    # The second result arrives at the third decision and cannot train its weight.
    resolve(memory, 0)
    resolve(memory, 1, when=START + timedelta(minutes=20))
    resolve(memory, 2)
    resolve(memory, 3, False)
    resolve(memory, 4, False)
    review = memory.compare(champion="A", challenger="B", underlying="NIFTY", min_paired_samples=2)
    row, = review.walk_forward_blends
    assert (row.underlying, row.regime, row.horizon_seconds) == ("NIFTY", "TREND", 300)
    assert (row.selected_pairs, row.scored_pairs) == (5, 2)
    assert row.mean_champion_weight == pytest.approx((1+.75)/2)
    assert row.blend_brier == pytest.approx((1+.75**2)/2)
    assert row.equal_weight_brier == .25 and row.challenger_brier == 0
    assert row.blend_brier > row.equal_weight_brier
    assert not review.model_weights_updated and not review.paper_order_authorized


def test_regime_and_market_histories_stay_separate_and_alias_cannot_add_support():
    memory = Stage73FOExperienceMemory()
    for i, (market, regime) in enumerate([("NIFTY", "TREND")]*3 + [("BANKNIFTY", "TREND"), ("NIFTY", "RANGE")]):
        r = stage72(i, market)
        add(memory, i, "A", .5, report=r, regime=regime)
        add(memory, i, "B", .9, report=r, regime=regime)
        resolve(memory, i)
    with pytest.raises(Stage73Blocked, match="another episode"):
        add(memory, 100, "B", .9, report=stage72(0))
    report = memory.compare(champion="A", challenger="B", min_paired_samples=2)
    assert not report.research_review_suggested
    assert "SEPARATE_UNDERLYING_REVIEWS_REQUIRED" in report.blockers
    assert {(r.underlying, r.regime): r.scored_pairs for r in report.walk_forward_blends} == {
        ("NIFTY", "TREND"): 1, ("BANKNIFTY", "TREND"): 0, ("NIFTY", "RANGE"): 0}
    assert memory.compare(champion="A", challenger="B", underlying="NIFTY", min_paired_samples=2).paired_count == 4


def test_unresolved_first_pair_occupies_its_window_before_any_label_selection():
    memory = Stage73FOExperienceMemory()
    for i, minute in enumerate((0, 2, 10, 20)):
        r = replace(stage72(i), observation_time=START + timedelta(minutes=minute))
        for model in ("A", "B"):
            add(memory, i, model, .5, report=r)
        if i:
            resolve(memory, i)
    report = memory.compare(champion="A", challenger="B", min_paired_samples=2)
    row, = report.walk_forward_blends
    assert (row.selected_pairs, row.overlapping_pairs_excluded, row.scored_pairs) == (3, 1, 0)
    assert report.unresolved_count == 1 and row.blend_brier is None


@pytest.mark.parametrize("bad", [10**400, -(10**400)])
def test_extreme_integer_probability_is_rejected_as_research_error(bad):
    with pytest.raises(Stage73Blocked, match="Probability"):
        add(Stage73FOExperienceMemory(), 0, "A", bad)


@pytest.mark.parametrize("field,bad", [("key", None), ("kind", 1),
                                       ("canonical_payload", object()), ("entry_sha256", [])])
def test_malformed_journal_metadata_fails_closed(field, bad):
    m = Stage73FOExperienceMemory()
    add(m, 0, "A", .5)
    m._journal[0] = replace(m._journal[0], **{field: bad})
    assert not m.verify_local_integrity()
    with pytest.raises(Stage73Blocked, match="integrity"):
        m.compare(champion="A", challenger="B")


@pytest.mark.parametrize("regimes", [("TREND", "TREND"), ("TREND", "RANGE")])
def test_overlapping_paired_windows_cannot_trigger_research_referral(regimes):
    m = Stage73FOExperienceMemory()
    for i, minute in enumerate((0, 2)):
        r = replace(stage72(i), observation_time=START + timedelta(minutes=minute))
        add(m, i, "A", .5, report=r, regime=regimes[i])
        add(m, i, "B", .9, report=r, regime=regimes[i])
        resolve(m, i, when=r.observation_time + timedelta(minutes=6))
    result = m.compare(champion="A", challenger="B", min_paired_samples=2)
    assert result.paired_count == 2 and result.lower_challenger_brier_observed
    assert not result.research_review_suggested
    assert "OVERLAPPING_PAIRED_FORECAST_WINDOWS" in result.blockers
    assert not result.model_weights_updated


def test_touching_paired_windows_do_not_count_as_overlapping():
    m = Stage73FOExperienceMemory()
    for i, minute in enumerate((0, 5)):
        r = replace(stage72(i), observation_time=START + timedelta(minutes=minute))
        add(m, i, "A", .5, report=r)
        add(m, i, "B", .9, report=r)
        resolve(m, i, when=r.observation_time + timedelta(minutes=5))
    result = m.compare(champion="A", challenger="B", min_paired_samples=2)
    assert result.research_review_suggested
    assert "OVERLAPPING_PAIRED_FORECAST_WINDOWS" not in result.blockers
