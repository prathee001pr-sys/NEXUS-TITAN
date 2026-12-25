"""Synthetic operator evidence for the research workflow. No market data in CI."""
import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import runpy
import sqlite3
from types import SimpleNamespace

import pytest

from nexus_titan.ai_agents import MarketAnalystAgent
from nexus_titan.data.fo_pilot import COLUMNS, JAN_DAYS
from nexus_titan.research.fo_agent_study import _calibration_diagnostics, _day_robustness, _fit, _learning_review, _score, run_study
from nexus_titan.research.fo_pilot import _trade_excursion
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.agents import EvolutionAgentCoordinator, SpecialistAgent

HERE = Path(__file__).parent
bar = runpy.run_path(str(HERE/"test_fo_contract_minutes.py"))["bar"]


def tape(path, *, reverse=False, gap=False):
    rows = [bar(i, side=side, day=day, close=110+i if side == "CE" else 210-i)
            for day in JAN_DAYS for side in ("CE", "PE") for i in range(65)
            if not (gap and i == 40)]
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, COLUMNS)
        writer.writeheader()
        writer.writerows(reversed(rows) if reverse else rows)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_study_restart_freezes_fit_and_counts_alias_reuse(tmp_path):
    path, db = tmp_path/"source.csv", tmp_path/"memory.sqlite"
    pin = tape(path)
    def invoke(phase):
        return run_study(path, "NIFTY", db, phase, csv_sha256=pin)
    with pytest.raises(ValueError, match="prerequisite"):
        invoke("validate")
    fit, review, audit = (invoke(phase) for phase in ("fit", "validate", "audit"))
    assert fit["dates"][-1] < review["dates"][0] <= review["dates"][-1] < audit["dates"][0]
    assert audit["retrieved_and_revalidated"] == [fit["record_id"], review["record_id"]]
    assert audit["comparison"]["baseline_hits"] == audit["comparison"]["baseline_calls"] == 180
    assert audit["comparison"]["fitted_brier_matched"] < audit["comparison"]["rule_brier_matched"]
    assert not audit["strategy_promotion_authorized"]
    lineage = LearningStore(db).market_analyst_lineage(audit["record_id"])
    assert [node["learning_id"] for node in lineage["nodes"]] == [
        fit["record_id"], review["record_id"], audit["record_id"]]
    assert len(lineage["edges"]) == 3
    assert not lineage["independent_test_verified"]
    assert not lineage["strategy_promotion_authorized"]
    diagnostics = audit["calibration_diagnostics"]
    assert diagnostics["matched_calls"] == audit["comparison"]["calibrated_calls"]
    assert diagnostics["fitted_brier_matched"] == audit["comparison"]["fitted_brier_matched"]
    assert not diagnostics["independent_test_verified"]
    replay = invoke("audit")
    assert replay["calibration_diagnostics"] == diagnostics
    assert replay["record_sha256"] == audit["record_sha256"]
    assert replay["added"] == 0 and replay["prior_scored_runs_in_this_store"] == 1
    lesson = LearningStore(db).get_learning(audit["learning_review_id"])
    assert json.loads(lesson.content) == audit["learning_review"]
    assert lesson.source == audit["learning_review_sha256"]
    assert replay["learning_review_id"] == lesson.learning_id
    assert replay["learning_review_sha256"] == lesson.source
    assert not audit["learning_review"]["strategy_promotion_authorized"]
    pin = tape(path, reverse=True)
    alias = invoke("fit")
    assert alias["source_sha256"] != fit["source_sha256"] and alias["cohort_sha256"] == fit["cohort_sha256"]
    assert alias["prior_distinct_registrations_in_this_store"] == 1
    invoke("validate")
    alias_audit = invoke("audit")
    assert alias_audit["learning_review_id"] == lesson.learning_id
    assert alias_audit["learning_review_sha256"] == lesson.source
    assert len(LearningStore(db).list_learnings(topic="fo-market-analyst-learning-review")) == 1
    assert replay["day_robustness"] == audit["day_robustness"] == alias_audit["day_robustness"]
    assert replay["day_robustness_id"] == audit["day_robustness_id"] == alias_audit["day_robustness_id"]
    day_lesson = LearningStore(db).get_learning(audit["day_robustness_id"])
    assert json.loads(day_lesson.content) == audit["day_robustness"]
    assert day_lesson.source == audit["day_robustness_sha256"]
    assert replay["day_robustness"]["meta_learning"] == alias_audit["day_robustness"]["meta_learning"]
    assert not audit["day_robustness"]["meta_learning"]["paper_order_authorized"]
    assert audit["day_robustness"]["directional_regime_mix_total_variation"] == {"validate": 0.0, "audit": 0.0}
    assert len(LearningStore(db).list_learnings(topic="fo-market-analyst-day-robustness")) == 1


def test_changed_lesson_cannot_score_later_cohort(tmp_path):
    path, db = tmp_path/"a.csv", tmp_path/"m.sqlite"
    pin = tape(path)
    fit = run_study(path, "NIFTY", db, "fit", csv_sha256=pin)
    from contextlib import closing
    with closing(sqlite3.connect(db)) as c, c:
        c.execute("UPDATE learnings SET content='{}' WHERE learning_id=?", (fit["record_id"],))
    with pytest.raises(ValueError, match="changed"):
        run_study(path, "NIFTY", db, "validate", csv_sha256=pin)
    assert len(LearningStore(db).list_learnings()) == 1


def test_gap_restarts_lookback_and_no_overnight_label(tmp_path):
    p = tmp_path/"gaps.csv"
    fit = run_study(p, "NIFTY", tmp_path/"m.sqlite", "fit", csv_sha256=tape(p, gap=True))
    assert all(row["labels"] == 24 for row in fit["sessions"].values())


def test_candidate_rejection_and_unseen_calibration_bucket():
    discovery = {"weak": {"n": 100, "hits": 30}, "strong": {"n": 100, "hits": 65}}
    fit = _fit(discovery)
    assert fit["abstain_regime"] == "weak"
    counts = {k: {"n": n, "hits": w, "rule_squared_error": 0}
              for k, n, w in [("weak", 50, 45), ("strong", 55, 22), ("unseen", 12, 6)]}
    review = _score(counts, fit)
    assert review["candidate_result"] == "REJECT"
    assert review["unsupported_calibration_calls"] == 12 and review["retained_calls"] == 67


@pytest.mark.parametrize("invalid", [{"low": 0}, {"high": float("nan")}, {"close": False}, {"volume": -1}])
def test_analyst_abstains_on_flat_or_corrupt_bars(invalid):
    flat = [{"open": 100, "low": 99, "high": 101, "close": 100, "volume": 1} for _ in range(20)]
    assert MarketAnalystAgent().analyze(flat).decision == "HOLD"
    flat[-1].update(invalid)
    assert MarketAnalystAgent().analyze(flat).decision == "HOLD"


def test_single_role_and_conflict_trace():
    from nexus_titan.intelligence.consensus import ConsensusEngine, Decision
    fixture = runpy.run_path(str(HERE/"test_signal_consensus.py"))
    buy, sell = fixture["proposal"]("A", "BUY"), fixture["proposal"]("B", "SELL")
    engine, state = ConsensusEngine(), fixture["state"]()
    assert engine.evaluate(state, [buy]).decision == Decision.WAIT_FOR_CONFIRMATION
    conflict = engine.evaluate(state, [buy, sell])
    assert conflict.supporting_roles == ("A",) and conflict.opposing_roles == ("B",)
    assert conflict.action is None


def test_failed_review_cannot_promote_or_log_exception_payload(tmp_path):
    engine = TitanEvolveEngine(LearningStore(tmp_path/"memory.sqlite"))
    proposal = engine.propose_improvement("a", "b", "c", "d")
    engine.record_experiment(proposal.proposal_id, 1, 2, "score", 40, True, True)
    class Broken(SpecialistAgent):
        agent_id = "RESEARCH_PROBE"
        def run(self, context):
            raise RuntimeError("private-example-text")
    c = EvolutionAgentCoordinator(engine, llm_enabled=False)
    c.agents = (Broken(), *c.agents)
    src = tmp_path/"src"
    src.mkdir()
    (src/"fixture.py").write_text("x = 1\n")
    outcomes = c.run_cycle({"test_summary": {"passed": True}, "human_approved": True,
                            "promote_skill": {"proposal_id": proposal.proposal_id, "name": "x",
                            "description": "x", "instructions": "x", "approved_by": "operator"}}, tmp_path)
    assert outcomes[0].status == "ERROR" and outcomes[-1].status == "BLOCKED"
    assert not engine.list_active_skills()
    with engine.store._connect() as db:
        assert all("private-example-text" not in row[0] for row in db.execute("SELECT details_json FROM audit_log"))


def test_excursions_exclude_path_after_intrabar_exit():
    bars = [SimpleNamespace(low=Decimal(98), high=Decimal(104)),
            SimpleNamespace(low=Decimal(20), high=Decimal(150))]
    trade = dict(side="LONG", entry_index=0, exit_index=1, entry_price=100, exit_price=95, exit_reason="STOP_LOSS")
    e = _trade_excursion(bars, trade)
    assert (e["mae_bps"], e["mfe_bps"], e["full_bars"]) == (500, 400, 1)
    assert _trade_excursion(bars, trade | {"exit_reason": "FINAL_CLOSE"})["mfe_bps"] == 5000


def test_calibration_diagnostics_pooled_comparator_and_unsupported_calls():
    discovery = {"weak": {"n": 100, "hits": 20}, "strong": {"n": 100, "hits": 80}}
    fit = _fit(discovery)
    counts = {k: {"n": n, "hits": hits, "rule_squared_error": n*2500}
              for k, n, hits in [("weak", 50, 10), ("strong", 50, 40), ("unseen", 12, 6)]}
    result = _calibration_diagnostics(discovery, counts, fit)
    assert result["pooled_fit_probability"] == 0.5
    assert result["matched_calls"] == 100 and result["unsupported_calls"] == 12
    assert result["matched_fraction"] == pytest.approx(100/112)
    assert result["fitted_brier_matched"] == _score(counts, fit)["fitted_brier_matched"]
    assert result["brier_gain_vs_pooled"] > 0
    assert not result["by_regime"]["unseen"]["supported"]
    assert not result["strategy_promotion_authorized"]
    reversed_counts = {k: dict(v, hits=v["n"]-v["hits"]) for k, v in counts.items()}
    assert _calibration_diagnostics(discovery, reversed_counts, fit)["brier_gain_vs_pooled"] < 0
    empty = _calibration_diagnostics({}, counts, _fit({}))
    assert empty["matched_calls"] == 0 and empty["pooled_brier_matched"] is None


def test_learning_review_requires_both_cohorts_and_detects_reversal():
    fit_groups = {"weak": {"n": 100, "hits": 20}, "strong": {"n": 100, "hits": 80}}
    discovery = {"fit": _fit(fit_groups), "by_regime": fit_groups, "profile": "NIFTY",
                 "cohort_sha256": "a"*64}
    def receipt(key, rows):
        groups = {k: {"n": n, "hits": hits, "rule_squared_error": n*2500}
                  for k, n, hits in rows}
        return {"cohort_sha256": key*64, "by_regime": groups,
                "comparison": _score(groups, discovery["fit"]), "disposition": "REJECT"}
    good = [("weak", 50, 10), ("strong", 50, 40)]
    bad = [("weak", 50, 40), ("strong", 50, 10)]
    thin = [("weak", 2, 0), ("unseen", 100, 50)]
    validate = receipt("b", good)
    for rows, expected in [(good, "FURTHER_PRIVATE_RESEARCH_ONLY"), (bad, "REJECT"),
                           (thin, "INSUFFICIENT_EVIDENCE")]:
        _, review = _learning_review(discovery, validate, receipt("c", rows))
        assert review["calibration_disposition"] == expected
        assert not review["independent_test_verified"] and not review["live_trading_authorized"]
    _, review = _learning_review(discovery, receipt("b", bad), receipt("c", thin))
    assert review["calibration_disposition"] == "REJECT"


def test_companion_conflict_rolls_back_receipt_and_cohort_use(tmp_path):
    store = LearningStore(tmp_path/"memory.sqlite")
    def row(key, content):
        return LearningRecord(key, "synthetic-test", content, "source", "2026-01-01T00:00:00Z",
                              0.0, "fixture", ())
    original = row("lesson", "original")
    store.add_learnings_once([original])
    receipt = row("receipt", "observation")
    with pytest.raises(ValueError, match="different evidence"):
        store.record_cohort_use(receipt, "a"*64, companions=(row("lesson", "changed"),))
    assert store.get_learning("receipt") is None
    assert store.get_learning("lesson") == original
    assert store.record_cohort_use(receipt, "a"*64, companions=(original,)) == (1, 0, 0)
    assert store.record_cohort_use(receipt, "a"*64, companions=(original,)) == (0, 1, 1)


def test_daily_robustness_rejects_pooled_success_with_day_reversal():
    fit_groups = {"weak": {"n": 100, "hits": 20}, "strong": {"n": 100, "hits": 80}}
    discovery = {"fit": _fit(fit_groups), "by_regime": fit_groups, "profile": "NIFTY",
                 "cohort_sha256": "a"*64}
    def counts(n, low, high):
        return {"weak": {"n": n, "hits": low, "rule_squared_error": n*2500},
                "strong": {"n": n, "hits": high, "rule_squared_error": n*2500}}
    def receipt(days, key):
        from collections import Counter, defaultdict
        combined = defaultdict(Counter)
        for items in days.values():
            for regime, row in items.items():
                combined[regime].update(row)
        groups = {k: dict(v) for k, v in combined.items()}
        return {"dates": list(days), "by_regime": groups, "cohort_sha256": key*64,
                "comparison": _score(groups, discovery["fit"]), "disposition": "REJECT"}
    valid = {"2024-01-08": counts(100, 20, 80), "2024-01-09": counts(100, 20, 80)}
    audit = {"2024-01-10": counts(200, 40, 160), "2024-01-11": counts(20, 16, 4)}
    v, a = receipt(valid, "b"), receipt(audit, "c")
    assert _learning_review(discovery, v, a)[1]["calibration_disposition"] == "FURTHER_PRIVATE_RESEARCH_ONLY"
    _, report = _day_robustness(discovery, v, a, {"validate": valid, "audit": audit})
    assert report["disposition"] == "REJECT"
    assert report["phases"]["audit"]["days"]["2024-01-11"]["outcome"] == "REJECT"
    assert not report["independent_test_verified"] and not report["strategy_promotion_authorized"]
    audit["2024-01-11"] = counts(2, 0, 2)
    a = receipt(audit, "d")
    assert _day_robustness(discovery, v, a, {"validate": valid, "audit": audit})[1]["disposition"] == "INSUFFICIENT_EVIDENCE"
    audit["2024-01-11"] = counts(100, 20, 80)
    with pytest.raises(ValueError, match="reconcile"):
        _day_robustness(discovery, v, a, {"validate": valid, "audit": audit})
    a = receipt(audit, "e")
    assert _day_robustness(discovery, v, a, {"validate": valid, "audit": audit})[1]["disposition"] == "FURTHER_PRIVATE_RESEARCH_ONLY"


def test_updated_analyst_must_refit_and_preserves_prior_cohort_usage(tmp_path, monkeypatch):
    import nexus_titan.research.fo_agent_study as study
    path, db = tmp_path / "fixture.csv", tmp_path / "memory.sqlite"
    pin = tape(path)
    def phase(step):
        return study.run_study(path, "NIFTY", db, step, csv_sha256=pin)
    first = phase("fit")
    phase("validate")
    old_audit = phase("audit")
    monkeypatch.setattr(study, "_protocol_sha256", lambda: "f"*64)
    with pytest.raises(ValueError, match="prerequisite"):
        phase("validate")
    current = phase("fit")
    phase("validate")
    new_audit = phase("audit")
    assert current["record_id"] != first["record_id"]
    assert current["cohort_sha256"] == first["cohort_sha256"]
    assert current["prior_distinct_registrations_in_this_store"] == 1
    assert new_audit["learning_review_id"] != old_audit["learning_review_id"]
    assert new_audit["day_robustness_id"] != old_audit["day_robustness_id"]
    assert new_audit["learning_review"]["protocol_sha256"] == current["protocol_sha256"]
    assert LearningStore(db).get_learning(old_audit["record_id"]).source == old_audit["record_sha256"]


def _omega_phases(validation, audit):
    def row(scores, n=60):
        return {"matched_calls": n, "total_directional_calls": 60,
                "brier": dict(zip(("neutral", "pooled", "rule", "fitted"), scores))}
    return {
        "validate": {"cohort_sha256": "a"*64, "days": {
            str(i): row(scores, n) for i, (scores, n) in enumerate(validation)}},
        "audit": {"cohort_sha256": "b"*64, "days": {
            str(i): row(scores, n) for i, (scores, n) in enumerate(audit)}},
    }


def test_omega_meta_selection_frozen_and_rejects_audit_reversal():
    from nexus_titan.research.fo_agent_study import _meta_learning_review
    good = ((.25, .22, .21, .10), 60)
    bad = ((.25, .22, .21, .40), 60)
    success = _meta_learning_review(_omega_phases([good, good], [good, good]))
    reversal = _meta_learning_review(_omega_phases([good, good], [good, bad]))
    assert success["selected_method"] == reversal["selected_method"] == "fitted"
    assert success["disposition"] == "FURTHER_PRIVATE_RESEARCH_ONLY"
    assert reversal["disposition"] == "REJECT"
    assert reversal["audit_days"]["1"]["alternative_minus_selected_brier"]["rule"] < 0
    assert not reversal["strategy_promotion_authorized"]
    assert not reversal["live_trading_authorized"]


def test_omega_minimax_prevents_one_bad_validation_day_and_ties_keep_baseline():
    from nexus_titan.research.fo_agent_study import _meta_learning_review
    first = ((.25, .20, .22, .01), 60)
    second = ((.25, .20, .22, .30), 60)
    result = _meta_learning_review(_omega_phases([first, second], [second]))
    assert result["selected_method"] == "pooled"
    assert result["disposition"] == "BASELINE_RETAINED"
    tie = ((.25, .25, .25, .25), 60)
    assert _meta_learning_review(_omega_phases([tie], [tie]))["selected_method"] == "neutral"


def test_omega_insufficient_coverage_never_confers_research_success():
    from nexus_titan.research.fo_agent_study import _meta_learning_review
    good = ((.25, .22, .21, .10), 60)
    thin = ((.25, .22, .21, .10), 2)
    assert _meta_learning_review(_omega_phases([good, thin], [good]))["selected_method"] is None
    result = _meta_learning_review(_omega_phases([good], [good, thin]))
    assert result["selected_method"] == "fitted"
    assert result["disposition"] == "INSUFFICIENT_EVIDENCE"


def test_omega_directional_regime_mix_shift():
    from nexus_titan.research.fo_agent_study import _regime_mix_shift
    fit = {"a": {"n": 50}, "b": {"n": 50}}
    assert _regime_mix_shift(fit, {"a": {"n": 100}, "b": {"n": 100}}) == 0
    assert _regime_mix_shift(fit, {"a": {"n": 100}}) == .5
    assert _regime_mix_shift(fit, {"c": {"n": 100}}) == 1
    assert _regime_mix_shift(fit, {}) is None


def test_omega_lineage_rejects_rehashed_parent_rewrite(tmp_path):
    from contextlib import closing
    from nexus_titan.research.fo_regime_review import _digest
    path, db = tmp_path / "source.csv", tmp_path / "memory.sqlite"
    pin = tape(path)
    fit, validate, audit = (run_study(path, "NIFTY", db, phase, csv_sha256=pin)
                            for phase in ("fit", "validate", "audit"))
    store = LearningStore(db)
    original = store.get_learning(audit["record_id"])
    body = json.loads(original.content)
    body["parent_ids"] = [validate["record_id"], fit["record_id"]]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE learnings SET content=?, source=? WHERE learning_id=?",
                     (json.dumps(body), _digest(body), original.learning_id))
    with pytest.raises(ValueError, match="lineage"):
        store.market_analyst_lineage(original.learning_id)


def test_omega_lineage_memory_agent_is_read_only(tmp_path):
    from nexus_titan.self_improvement.agents import EvolutionAgentContext, LearningMemoryAgent
    path, db = tmp_path / "source.csv", tmp_path / "memory.sqlite"
    fit = run_study(path, "NIFTY", db, "fit", csv_sha256=tape(path))
    engine = TitanEvolveEngine(LearningStore(db))
    context = EvolutionAgentContext(engine, {"memory_lineage_id": fit["record_id"]})
    outcome = LearningMemoryAgent().run(context)
    assert outcome.status == "COMPLETED"
    assert outcome.artifacts["research_lineage"]["nodes"][0]["phase"] == "fit"
    assert context.shared["memory_references"] == []
    assert len(engine.store.list_learnings()) == 1
    assert not outcome.artifacts["research_lineage"]["paper_order_authorized"]


def test_omega_lineage_rejects_missing_record(tmp_path):
    store = LearningStore(tmp_path / "memory.sqlite")
    with pytest.raises(ValueError, match="missing or invalid"):
        store.market_analyst_lineage("a" * 64)


def test_omega_promotion_requires_complete_default_specialist_roster(tmp_path, monkeypatch):
    from nexus_titan.self_improvement.agents import DEFAULT_SPECIALIST_AGENTS
    engine = TitanEvolveEngine(LearningStore(tmp_path / "memory.sqlite"))
    called = []
    monkeypatch.setattr(engine, "approve_and_promote_skill", lambda **kw: called.append(kw))
    coordinator = EvolutionAgentCoordinator(engine, llm_enabled=False)
    coordinator.agents = tuple(a for a in DEFAULT_SPECIALIST_AGENTS if a.agent_id != "KNOWLEDGE_DISCOVERY")
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "fixture.py").write_text("x = 1\n")
    outcomes = coordinator.run_cycle({
        "test_summary": {"passed": True}, "human_approved": True,
        "promote_skill": {"proposal_id": "fixture", "name": "x", "description": "x",
                          "instructions": "x", "approved_by": "operator"},
    }, root)
    assert next(o for o in outcomes if o.agent_id == "QUALITY_ASSURANCE").status == "PASS"
    assert outcomes[-1].status == "BLOCKED"
    assert not called


def test_omega_coordinator_rejects_mismatched_outcome_identity(tmp_path):
    from nexus_titan.self_improvement.agents import AgentOutcome
    class Mislabelled(SpecialistAgent):
        agent_id = "RESEARCH_PROBE"
        def run(self, context):
            return AgentOutcome("QUALITY_ASSURANCE", "PASS", "not a valid role")
    coordinator = EvolutionAgentCoordinator(
        TitanEvolveEngine(LearningStore(tmp_path / "memory.sqlite")), llm_enabled=False)
    coordinator.agents = (Mislabelled(),)
    outcome = coordinator.run_cycle()[0]
    assert outcome.agent_id == "RESEARCH_PROBE" and outcome.status == "ERROR"


def test_omega_audit_lineage_resolves_reviews_and_meta_learning(tmp_path):
    path, db = tmp_path / "source.csv", tmp_path / "memory.sqlite"
    pin = tape(path)
    fit, validate, audit = (run_study(path, "NIFTY", db, phase, csv_sha256=pin)
                            for phase in ("fit", "validate", "audit"))
    store = LearningStore(db)
    graph = store.market_analyst_lineage(audit["record_id"])
    reviews = {row["kind"]: row for row in graph["linked_reviews"]}
    assert reviews["learning-review"]["learning_id"] == audit["learning_review_id"]
    assert reviews["day-robustness"]["learning_id"] == audit["day_robustness_id"]
    assert reviews["learning-review"]["calibration_disposition"] == audit["learning_review"]["calibration_disposition"]
    assert reviews["day-robustness"]["selected_method"] == audit["day_robustness"]["meta_learning"]["selected_method"]
    assert len(graph["review_links"]) == 6
    assert len(graph["edges"]) == 3
    assert not graph["paper_order_authorized"]
    assert store.market_analyst_lineage(fit["record_id"])["linked_reviews"] == []
    assert store.market_analyst_lineage(validate["record_id"])["linked_reviews"] == []
    assert LearningStore(db).market_analyst_lineage(audit["record_id"]) == graph


@pytest.mark.parametrize("change", ["missing", "cohort", "authority", "dates", "meta_authority"])
def test_omega_linked_review_integrity_fails_closed(tmp_path, change):
    from contextlib import closing
    from nexus_titan.research.fo_regime_review import _digest
    path, db = tmp_path / "source.csv", tmp_path / "memory.sqlite"
    pin = tape(path)
    _, _, audit = (run_study(path, "NIFTY", db, phase, csv_sha256=pin)
                    for phase in ("fit", "validate", "audit"))
    store = LearningStore(db)
    identity = audit["day_robustness_id"]
    body = json.loads(store.get_learning(identity).content)
    with closing(sqlite3.connect(db)) as conn, conn:
        if change == "missing":
            conn.execute("DELETE FROM learnings WHERE learning_id=?", (identity,))
        else:
            if change == "cohort":
                body["phases"]["audit"]["cohort_sha256"] = "b" * 64
            elif change == "authority":
                body["paper_order_authorized"] = True
            elif change == "dates":
                body["phases"]["audit"]["days"].pop(next(iter(body["phases"]["audit"]["days"])))
            else:
                body["meta_learning"]["strategy_promotion_authorized"] = True
            conn.execute("UPDATE learnings SET content=?, source=? WHERE learning_id=?",
                         (json.dumps(body), _digest(body), identity))
    with pytest.raises(ValueError, match="linked"):
        store.market_analyst_lineage(audit["record_id"])


def test_omega_meta_minimax_winner_with_weak_validation_day_is_not_credited():
    from nexus_titan.research.fo_agent_study import _meta_learning_review
    # Fitted minimizes the worst-day loss, but pooled wins on day zero.
    first = ((.25, .05, .24, .10), 60)
    second = ((.25, .24, .24, .10), 60)
    good = ((.25, .22, .21, .10), 60)
    result = _meta_learning_review(_omega_phases([first, second], [good, good]))
    assert result["selected_method"] == "fitted"
    assert result["disposition"] == "REJECT"
    assert not result["selected_method_strictly_better_each_validation_day"]
    assert result["validation_minimum_daily_gain_vs_alternatives"]["0"] < 0


@pytest.mark.parametrize("validation_count,audit_count", [(1, 1), (1, 2), (2, 1)])
def test_omega_meta_requires_two_days_for_positive_fitted_review(validation_count, audit_count):
    from nexus_titan.research.fo_agent_study import _meta_learning_review
    good = ((.25, .22, .21, .10), 60)
    result = _meta_learning_review(_omega_phases([good]*validation_count, [good]*audit_count))
    assert result["selected_method"] == "fitted"
    assert result["disposition"] == "INSUFFICIENT_EVIDENCE"
    assert not result["minimum_day_coverage_met"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -0.01, 1.01, True, "0.1", None])
@pytest.mark.parametrize("phase", ["validate", "audit"])
def test_omega_meta_invalid_brier_never_counts_as_evidence(value, phase):
    from nexus_titan.research.fo_agent_study import _meta_learning_review
    good = ((.25, .22, .21, .10), 60)
    phases = _omega_phases([good, good], [good, good])
    phases[phase]["days"]["0"]["brier"]["fitted"] = value
    result = _meta_learning_review(phases)
    assert result["disposition"] == "INSUFFICIENT_EVIDENCE"
    assert not result["independent_test_verified"]
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("matched,total", [(61,60),(True,60),(60,False),(30.0,60),(60,-1),(29,60)])
def test_omega_meta_invalid_or_insufficient_counts_never_count(matched, total):
    from nexus_titan.research.fo_agent_study import _meta_learning_review
    good = ((.25, .22, .21, .10), 60)
    phases = _omega_phases([good, good], [good, good])
    phases["audit"]["days"]["0"].update(matched_calls=matched, total_directional_calls=total)
    result = _meta_learning_review(phases)
    assert result["disposition"] == "INSUFFICIENT_EVIDENCE"
    assert not result["paper_order_authorized"]
