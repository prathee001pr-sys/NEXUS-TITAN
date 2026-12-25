"""Minimal OMEGA research improvements, all evidence synthetic."""
from datetime import datetime, timedelta, timezone

import pytest

from nexus_titan.self_improvement import research_campaign as campaign
from nexus_titan.self_improvement.engine import LearningStore
from nexus_titan.self_improvement.experimentation import StrategyComparison, StrategyEvidence


def evidence(key, folds, *, total=6.0, drawdown=2.0):
    return StrategyEvidence(key, key, total, 60, drawdown, "ROBUST_CANDIDATE",
                            tuple(folds), "INDIAN_STATUTORY", "FUTURES")


def test_shortlist_prefers_worst_fold_and_reports_counterfactual_gains():
    from dataclasses import asdict
    base = evidence("sma", (1, 1, 1), total=3)
    rows = {}
    for key, candidate in (
        ("ema", evidence("ema", (1.1, 5, 5), total=12)),
        ("rsi", evidence("rsi", (2, 2, 2), total=6)),
        ("macd", evidence("macd", (0, 6, 6), total=12)),
    ):
        rows[key] = {"baseline": asdict(base), "candidate": asdict(candidate),
                     "review": campaign._review(base, candidate, 30)}
    ranked, diagnostics = campaign._robust_shortlist(rows)
    assert ranked == ["rsi", "ema"]
    assert diagnostics["rsi"]["paired_fold_gain_pct_points"] == [1, 1, 1]
    assert diagnostics["macd"]["worst_fold_gain_pct_points"] == -1
    assert not diagnostics["macd"]["eligible"]


def fixture():
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    return [{"timestamp": (start + timedelta(minutes=i)).isoformat(),
             "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000}
            for i in range(100)]


def test_campaign_reconciles_baseline_across_restart(tmp_path, monkeypatch):
    candles = fixture()
    db = tmp_path / "memory.db"
    settings = dict(data_sha256=campaign.campaign_data_sha256(candles),
                    contract_id="SYNTHETIC.NIFTY", instrument_type="FUTURES",
                    baseline_key="sma", instrument_lot_size=1, starting_capital=100000,
                    stop_loss_pct=2, max_new_trials=1)
    calls = []

    def compare(self, data, baseline_key, candidate_key, **options):
        calls.append(candidate_key)
        base = evidence(baseline_key, (1, 1, 1), total=3 if len(calls) == 1 else 4)
        candidate = evidence(candidate_key, (2, 2, 2), total=6)
        return StrategyComparison(base, candidate, 60, True, ())

    monkeypatch.setattr(campaign.StrategyExperimentRunner, "compare", compare)
    first = campaign.run_research_campaign(LearningStore(db), candles, **settings)
    assert first["new_trials"] == 1 and first["shortlist_rule"].startswith("WORST")
    assert not first["paper_order_authorized"]
    with pytest.raises(ValueError, match="Inconsistent campaign baseline"):
        campaign.run_research_campaign(LearningStore(db), candles, **settings)
    assert len(LearningStore(db).list_learnings(topic=campaign.TOPIC)) == 1


def test_empty_shortlist_is_not_evidence():
    assert campaign._robust_shortlist({}) == ([], {})
