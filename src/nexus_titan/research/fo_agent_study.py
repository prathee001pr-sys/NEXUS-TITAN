"""Retrospective probability calibration and one-change abstention research.

Each phase reads a hash-pinned partition. Only complete, same-contract minute
windows inside that phase's dates have labels. The caller supplies no scores.
"""
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from importlib.util import find_spec
import json
import math

from nexus_titan.ai_agents.agent_system import MarketAnalystAgent
from nexus_titan.data.fo_pilot import JAN_DAYS, read_pilot
from nexus_titan.research.fo_regime_review import _digest
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore

SCHEMA = "titan.fo.market-analyst-study.v2"
DATES = {"fit": JAN_DAYS[:4], "validate": JAN_DAYS[4:6], "audit": JAN_DAYS[6:]}
MIN_CALLS = 30


def _protocol_sha256():
    """Bind the analyst, indicators, source reader and scoring implementation."""
    pins = {}
    for module in (__name__, "nexus_titan.ai_agents.agent_system",
                   "nexus_titan.research.indicators", "nexus_titan.data.fo_pilot"):
        spec = find_spec(module)
        source = spec.loader.get_source(module) if spec and spec.loader else None
        if source is None:
            raise ValueError("Market analyst protocol source unavailable")
        pins[module] = _digest(source)
    return _digest(pins)


def _observe(contracts, bars, dates, *, day_groups=None):
    analyst = MarketAnalystAgent()
    groups = defaultdict(Counter)
    sessions = {}
    by_contract_day = defaultdict(list)
    included_days = set(dates)
    included_contracts = set(contracts)
    for (contract, stamp), value in bars.items():
        day = stamp.date()
        if contract in included_contracts and day in included_days:
            by_contract_day[contract, day].append((stamp, value[0]))
    for contract in contracts:
        for day in dates:
            daily = day_groups.setdefault(day.isoformat(), defaultdict(Counter)) if day_groups is not None else None
            rows = sorted(by_contract_day[contract, day])
            window = deque(maxlen=20)
            observed = []
            labels = holds = 0
            previous = None
            for stamp, bar in rows:
                if previous is not None and stamp - previous != timedelta(minutes=1):
                    window.clear()
                if len(window) == 20:
                    assessment = analyst.analyze(list(window))
                    labels += 1
                    if assessment.decision == "HOLD":
                        holds += 1
                    else:
                        delta = float(bar.close) - window[-1]["close"]
                        hit = (delta > 0 if assessment.decision == "BUY" else delta < 0)
                        bucket = groups[assessment.regime]
                        bucket["n"] += 1
                        bucket["hits"] += int(hit)
                        # Integer sufficient statistics for the legacy rule-score Brier.
                        p = round(assessment.confidence * 100)
                        rule_error = (p - int(hit) * 100) ** 2
                        bucket["rule_squared_error"] += rule_error
                        if daily is not None:
                            day_bucket = daily[assessment.regime]
                            day_bucket["n"] += 1
                            day_bucket["hits"] += int(hit)
                            day_bucket["rule_squared_error"] += rule_error
                candle = {k: float(getattr(bar, k)) for k in ("open", "high", "low", "close", "volume")}
                window.append(candle)
                observed.append([stamp.isoformat(), *candle.values()])
                previous = stamp
            sessions[f"{contract.name}/{day}"] = {"bars": len(rows), "labels": labels, "holds": holds,
                                               "observation_sha256": _digest(observed)}
    return {k: dict(v) for k, v in sorted(groups.items())}, sessions


def _fit(groups):
    rates = {k: [v["hits"] + 1, v["n"] + 2] for k, v in groups.items() if v["n"] >= MIN_CALLS}
    weak = [k for k in rates if 2 * groups[k]["hits"] < groups[k]["n"]]
    withheld = min(weak, key=lambda k: (Fraction(groups[k]["hits"], groups[k]["n"]), k), default=None)
    return {"laplace_rates": rates, "abstain_regime": withheld, "baseline": "SMA20_ATR14_DIRECTIONAL_EFFICIENCY20",
            "candidate": "ABSTAIN_ONE_DISCOVERY_REGIME",
            "hypothesis": "Withholding the weakest discovery regime improves next-minute directional hit rate.",
            "minimum_removed_and_retained": MIN_CALLS, "minimum_retained_fraction": "1/2",
            "success_rule": "Higher hit rate on both later cohorts with required coverage in each.",
            "risk": "Lower signal coverage; directional labels do not measure execution or cash."}


def _score(groups, fit):
    n = hits = calibrated_n = rule_error = 0
    error = Fraction()
    for regime, counts in groups.items():
        count, wins = counts["n"], counts["hits"]
        n += count
        hits += wins
        if regime in fit["laplace_rates"]:
            p = Fraction(*fit["laplace_rates"][regime])
            error += wins * (1-p)**2 + (count-wins) * p**2
            rule_error += counts["rule_squared_error"]
            calibrated_n += count
    removed = groups.get(fit["abstain_regime"], {})
    removed_n = removed.get("n", 0)
    retained = n - removed_n
    retained_hits = hits - removed.get("hits", 0)
    supported = min(removed_n, retained) >= MIN_CALLS and retained * 2 >= n
    verdict = "INSUFFICIENT_COVERAGE"
    if supported:
        verdict = "HIGHER_HIT_RATE" if retained_hits*n > hits*retained else "REJECT"
    return {"baseline_calls": n, "baseline_hits": hits, "retained_calls": retained,
            "retained_hits": retained_hits, "removed_calls": removed_n,
            "calibrated_calls": calibrated_n, "unsupported_calibration_calls": n-calibrated_n,
            "rule_brier_matched": rule_error/(10000*calibrated_n) if calibrated_n else None,
            "fitted_brier_matched": float(error/calibrated_n) if calibrated_n else None,
            "candidate_result": verdict}


def _calibration_diagnostics(discovery, groups, fit):
    """Compare frozen regime rates with a pooled fit-only baseline on matched calls.

    Derived diagnostics deliberately leave v1 persisted receipts unchanged.
    Neither these retrospective comparisons nor their sample counts confer authority.
    """
    rates = fit["laplace_rates"]
    fit_n = sum(discovery[k]["n"] for k in rates)
    fit_hits = sum(discovery[k]["hits"] for k in rates)
    pooled = Fraction(fit_hits + 1, fit_n + 2) if fit_n else None
    matched = 0
    fitted_error = pooled_error = Fraction()
    by_regime = {}
    for regime, counts in sorted(groups.items()):
        n, hits = counts["n"], counts["hits"]
        if regime not in rates:
            by_regime[regime] = {"calls": n, "hits": hits, "supported": False}
            continue
        probability = Fraction(*rates[regime])
        regime_error = hits * (1-probability)**2 + (n-hits) * probability**2
        constant_error = hits * (1-pooled)**2 + (n-hits) * pooled**2
        fitted_error += regime_error
        pooled_error += constant_error
        matched += n
        by_regime[regime] = {
            "calls": n, "hits": hits, "supported": True,
            "fit_calls": discovery[regime]["n"],
            "fitted_probability": float(probability),
            "fitted_brier": float(regime_error/n),
            "pooled_brier": float(constant_error/n),
            "rule_brier": counts["rule_squared_error"]/(10000*n),
        }
    total = sum(v["n"] for v in groups.values())
    return {
        "schema": "titan.fo.calibration-diagnostics.v1",
        "fit_calls": fit_n,
        "pooled_fit_probability": float(pooled) if pooled is not None else None,
        "matched_calls": matched, "unsupported_calls": total-matched,
        "matched_fraction": matched/total if total else None,
        "fitted_brier_matched": float(fitted_error/matched) if matched else None,
        "pooled_brier_matched": float(pooled_error/matched) if matched else None,
        "neutral_brier_matched": 0.25 if matched else None,
        "brier_gain_vs_pooled": float((pooled_error-fitted_error)/matched) if matched else None,
        "by_regime": by_regime,
        "independent_test_verified": False,
        "strategy_promotion_authorized": False,
    }


def _learning_review(discovery, validation, audit):
    """Review the fixed calibration challenger on both later retrospective cohorts.

    Matching coverage and minimum counts are descriptive gates, not statistical
    independence: overlapping windows and previously inspected dates remain.
    """
    fit = discovery["fit"]
    comparisons = {}
    for phase, receipt in (("validate", validation), ("audit", audit)):
        diagnostic = _calibration_diagnostics(discovery["by_regime"], receipt["by_regime"], fit)
        score = receipt["comparison"]
        matched = diagnostic["matched_calls"]
        total = matched + diagnostic["unsupported_calls"]
        adequate = matched >= MIN_CALLS and matched * 2 >= total
        fitted = diagnostic["fitted_brier_matched"]
        if not adequate:
            outcome = "INSUFFICIENT_COVERAGE"
        else:
            baselines = (diagnostic["pooled_brier_matched"], diagnostic["neutral_brier_matched"],
                         score["rule_brier_matched"])
            outcome = "BEATS_ALL_BASELINES" if all(fitted < p for p in baselines) else "REJECT"
        comparisons[phase] = {
            "cohort_sha256": receipt["cohort_sha256"], "outcome": outcome,
            "matched_calls": matched, "total_directional_calls": total,
            "fitted_brier": fitted, "pooled_brier": diagnostic["pooled_brier_matched"],
            "neutral_brier": diagnostic["neutral_brier_matched"],
            "rule_brier": score["rule_brier_matched"],
            "abstention_outcome": score["candidate_result"],
        }
    outcomes = [item["outcome"] for item in comparisons.values()]
    verdict = ("REJECT" if "REJECT" in outcomes else
               "FURTHER_PRIVATE_RESEARCH_ONLY" if outcomes == ["BEATS_ALL_BASELINES"]*2
               else "INSUFFICIENT_EVIDENCE")
    content = {
        "schema": "titan.fo.market-analyst-learning-review.v1",
        "profile": discovery["profile"], "fit_cohort_sha256": discovery["cohort_sha256"],
        "fit": fit, "comparisons": comparisons, "calibration_disposition": verdict,
        "abstention_disposition": audit["disposition"],
        "minimum_matched_calls": MIN_CALLS, "minimum_matched_fraction": "1/2",
        "independent_test_verified": False, "strategy_promotion_authorized": False,
        "paper_order_authorized": False, "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }
    # Use semantic cohort identities instead of file hashes so byte-order aliases
    # cannot turn the same experiment into a new learning observation.
    content["protocol_sha256"] = discovery.get("protocol_sha256")
    identity = _digest([content["schema"], content["protocol_sha256"], content["profile"], content["fit_cohort_sha256"],
                        validation["cohort_sha256"], audit["cohort_sha256"]])
    return identity, content


def _meta_learning_review(phases):
    """Select a frozen scoring method on validation only; audit without refitting.

    Minimize worst-day matched Brier rather than optimizing pooled accuracy.
    Retrospective diagnostics only; no independent evidence or trading authority.
    """
    methods = ("neutral", "pooled", "rule", "fitted")
    validation = phases["validate"]["days"]
    audit = phases["audit"]["days"]

    def covered(days):
        if not days:
            return False
        for row in days.values():
            matched = row.get("matched_calls")
            total = row.get("total_directional_calls")
            scores = row.get("brier")
            if (type(matched) is not int or type(total) is not int
                    or not MIN_CALLS <= matched <= total or matched * 2 < total
                    or type(scores) is not dict
                    or any(type(scores.get(method)) not in (int, float)
                           or not 0 <= scores[method] <= 1
                           or not math.isfinite(scores[method]) for method in methods)):
                return False
        return True

    validation_worst = (
        {method: max(row["brier"][method] for row in validation.values())
         for method in methods} if covered(validation) else {}
    )
    # Near ties prefer the simpler fixed baseline, in the stated order.
    selected = None
    if validation_worst:
        best = min(validation_worst.values())
        selected = next(method for method in methods
                        if validation_worst[method] <= best + 1e-12)

    audit_comparisons = {}
    for day, row in sorted(audit.items()):
        if selected is None or not covered({day: row}):
            audit_comparisons[day] = {"outcome": "INSUFFICIENT_COVERAGE"}
            continue
        scores = row["brier"]
        selected_loss = scores[selected]
        # Paired counterfactual scores, not simulated trading returns.
        deltas = {method: scores[method] - selected_loss for method in methods
                  if method != selected}
        audit_comparisons[day] = {
            "outcome": ("WORSE_THAN_ALTERNATIVE" if min(deltas.values()) < -1e-12
                        else "BETTER_THAN_ALL" if min(deltas.values()) > 1e-12
                        else "TIED_OR_MATCHED"),
            "selected_brier": selected_loss,
            "alternative_minus_selected_brier": deltas,
        }
    # A minimax winner is a selection result, not evidence that the challenger
    # beats each comparator on every observed validation day. Never reselect
    # using the audit scores. Require at least two dates in each partition
    # before giving a fitted method even a further-private-research verdict.
    validation_gains = {}
    if selected is not None:
        for day, row in sorted(validation.items()):
            scores = row["brier"]
            validation_gains[day] = min(scores[method] - scores[selected]
                                        for method in methods if method != selected)
    outcomes = [row["outcome"] for row in audit_comparisons.values()]
    sufficient_days = len(validation) >= 2 and len(audit) >= 2
    stable_validation = bool(validation_gains) and all(gain > 1e-12 for gain in validation_gains.values())
    if selected is None:
        disposition = "INSUFFICIENT_EVIDENCE"
    elif "WORSE_THAN_ALTERNATIVE" in outcomes:
        disposition = "REJECT"
    elif not outcomes or "INSUFFICIENT_COVERAGE" in outcomes:
        disposition = "INSUFFICIENT_EVIDENCE"
    elif selected != "fitted":
        disposition = "BASELINE_RETAINED"
    elif not sufficient_days:
        disposition = "INSUFFICIENT_EVIDENCE"
    elif stable_validation and all(outcome == "BETTER_THAN_ALL" for outcome in outcomes):
        disposition = "FURTHER_PRIVATE_RESEARCH_ONLY"
    else:
        disposition = "REJECT"
    return {
        "schema": "titan.fo.market-analyst-meta-learning.v1",
        "selection_rule": "MINIMUM_VALIDATION_WORST_DAY_MATCHED_BRIER",
        "validation_cohort_sha256": phases["validate"]["cohort_sha256"],
        "audit_cohort_sha256": phases["audit"]["cohort_sha256"],
        "validation_worst_day_brier": validation_worst,
        "validation_minimum_daily_gain_vs_alternatives": validation_gains,
        "minimum_days_per_later_partition": 2,
        "minimum_day_coverage_met": sufficient_days,
        "selected_method_strictly_better_each_validation_day": stable_validation,
        "selected_method": selected,
        "audit_days": audit_comparisons,
        "disposition": disposition,
        "independent_test_verified": False,
        "strategy_promotion_authorized": False,
        "paper_order_authorized": False,
        "live_trading_authorized": False,
        "broker_orders_transmitted": 0,
    }


def _regime_mix_shift(discovery, later):
    """Descriptive total variation of directional-call regime mix, not concept drift."""
    before = sum(row["n"] for row in discovery.values())
    after = sum(row["n"] for row in later.values())
    if not before or not after:
        return None
    regimes = sorted(discovery.keys() | later.keys())
    distance = sum(abs(Fraction(discovery.get(k, {}).get("n", 0), before)
                       - Fraction(later.get(k, {}).get("n", 0), after)) for k in regimes)
    return float(distance / 2)


def _day_robustness(discovery, validation, audit, by_phase):
    """Check each later calendar day, grouping contracts to avoid pseudo-replication.

    Descriptive stress test only: these are reused dates and the daily labels
    overlap. No p-values, independence, execution quality or promotion implied.
    All comparators are frozen on the discovery partition; no day-specific refit.
    """
    rates = discovery["fit"]["laplace_rates"]
    groups = discovery["by_regime"]
    n_fit = sum(groups[k]["n"] for k in rates)
    pooled = Fraction(sum(groups[k]["hits"] for k in rates) + 1, n_fit + 2) if n_fit else None
    phases = {}
    for phase, receipt in (("validate", validation), ("audit", audit)):
        daily = by_phase[phase]
        if set(daily) != set(receipt["dates"]):
            raise ValueError("Daily evidence does not match the phase dates")
        # Reconcile the complete daily decomposition to the pinned phase totals.
        combined = defaultdict(Counter)
        for items in daily.values():
            for regime, counts in items.items():
                combined[regime].update(counts)
        if {k: dict(v) for k, v in combined.items()} != receipt["by_regime"]:
            raise ValueError("Daily evidence does not reconcile to phase totals")
        results = {}
        for day, items in sorted(daily.items()):
            total = sum(v["n"] for v in items.values())
            matched = 0
            candidate_error = pooled_error = rule_error = Fraction()
            for regime, counts in sorted(items.items()):
                if regime not in rates:
                    continue
                n, hits = counts["n"], counts["hits"]
                p = Fraction(*rates[regime])
                matched += n
                candidate_error += hits * (1-p)**2 + (n-hits) * p**2
                pooled_error += hits * (1-pooled)**2 + (n-hits) * pooled**2
                rule_error += Fraction(counts["rule_squared_error"], 10000)
            errors = {"fitted": candidate_error, "pooled": pooled_error,
                      "neutral": Fraction(matched, 4), "rule": rule_error}
            outcome = "INSUFFICIENT_COVERAGE"
            if matched >= MIN_CALLS and matched * 2 >= total:
                outcome = ("BEATS_ALL_BASELINES" if all(candidate_error < errors[k]
                           for k in ("pooled", "neutral", "rule")) else "REJECT")
            results[day] = {"matched_calls": matched, "total_directional_calls": total,
                            "outcome": outcome,
                            "brier": {k: float(v/matched) if matched else None for k, v in errors.items()}}
        phases[phase] = {"cohort_sha256": receipt["cohort_sha256"], "days": results}
    outcomes = [d["outcome"] for phase in phases.values() for d in phase["days"].values()]
    disposition = ("REJECT" if "REJECT" in outcomes else
                   "FURTHER_PRIVATE_RESEARCH_ONLY" if outcomes and all(
                       o == "BEATS_ALL_BASELINES" for o in outcomes) else "INSUFFICIENT_EVIDENCE")
    report = {"schema": "titan.fo.market-analyst-day-robustness.v1",
              "profile": discovery["profile"], "fit_cohort_sha256": discovery["cohort_sha256"],
              "phases": phases, "disposition": disposition,
              "minimum_matched_calls_per_day": MIN_CALLS, "minimum_matched_fraction": "1/2",
              "independent_test_verified": False, "strategy_promotion_authorized": False,
              "paper_order_authorized": False, "live_trading_authorized": False,
              "broker_orders_transmitted": 0}
    report["meta_learning"] = _meta_learning_review(phases)
    report["directional_regime_mix_total_variation"] = {
        phase: _regime_mix_shift(discovery["by_regime"], receipt["by_regime"])
        for phase, receipt in (("validate", validation), ("audit", audit))
    }
    report["protocol_sha256"] = discovery.get("protocol_sha256")
    identity = _digest([report["schema"], report["protocol_sha256"], report["profile"], report["fit_cohort_sha256"],
                        validation["cohort_sha256"], audit["cohort_sha256"]])
    return identity, report


def run_study(path, profile, memory, phase, *, csv_sha256=None):
    if profile not in {"NIFTY", "BANKNIFTY"} or phase not in DATES:
        raise ValueError("Unsupported study scope")
    contracts, bars, _, pin = read_pilot(path, profile, csv_sha256=csv_sha256)
    store = LearningStore(memory)
    protocol = _protocol_sha256()
    parents = []
    receipts = []
    fit = None
    by_phase = {}
    for step, dates in DATES.items():
        daily = {}
        groups, sessions = _observe(contracts, bars, dates, day_groups=daily)
        by_phase[step] = daily
        if not all(s["labels"] > 0 for s in sessions.values()):
            raise ValueError("Each expected contract and session needs a labeled window")
        cohort = _digest({key: row["observation_sha256"] for key, row in sessions.items()})
        identity = _digest([SCHEMA, protocol, profile, pin, step])
        record = {"schema": SCHEMA, "protocol_sha256": protocol, "profile": profile, "source_sha256": pin, "phase": step,
                  "cohort_sha256": cohort, "parent_ids": list(parents), "dates": [d.isoformat() for d in dates],
                  "sessions": sessions, "by_regime": groups, "independent_test_verified": False,
                  "strategy_promotion_authorized": False, "paper_order_authorized": False,
                  "live_trading_authorized": False, "broker_orders_transmitted": 0}
        if step == "fit":
            record["fit"] = _fit(groups)
        else:
            record["comparison"] = _score(groups, fit)
        if step == "audit":
            outcomes = [receipts[1]["comparison"]["candidate_result"], record["comparison"]["candidate_result"]]
            record["disposition"] = ("REJECT" if "REJECT" in outcomes else
                                     "FURTHER_PRIVATE_RESEARCH_ONLY" if outcomes == ["HIGHER_HIT_RATE"]*2
                                     else "INSUFFICIENT_EVIDENCE")
        encoded = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
        row = LearningRecord(identity, "fo-market-analyst-study", encoded, _digest(record),
                             datetime.now(timezone.utc).isoformat(), 0.0,
                             "Retrospective study on previously inspected dates.", ("research-only", step, profile))
        if step == phase:
            diagnostics = ({"calibration_diagnostics": _calibration_diagnostics(receipts[0]["by_regime"], groups, fit)}
                           if step != "fit" else {})
            companions = ()
            review_result = {}
            if step == "audit":
                review_id, review = _learning_review(receipts[0], receipts[1], record)
                review_row = LearningRecord(
                    review_id, "fo-market-analyst-learning-review",
                    json.dumps(review, sort_keys=True, separators=(",", ":"), allow_nan=False),
                    _digest(review), row.learned_at, 0.0,
                    "Retrospective matched-cohort challenger review; no independent evidence.",
                    ("research-only", profile, review["calibration_disposition"], review["abstention_disposition"]))
                day_id, day_review = _day_robustness(receipts[0], receipts[1], record, by_phase)
                day_row = LearningRecord(
                    day_id, "fo-market-analyst-day-robustness",
                    json.dumps(day_review, sort_keys=True, separators=(",", ":"), allow_nan=False),
                    _digest(day_review), row.learned_at, 0.0,
                    "Retrospective daily robustness diagnostic; no independent evidence.",
                    ("research-only", profile, day_review["disposition"]))
                companions = (review_row, day_row)
                review_result = {"learning_review_id": review_id, "learning_review_sha256": review_row.source,
                                 "learning_review": review, "day_robustness_id": day_id,
                                 "day_robustness_sha256": day_row.source, "day_robustness": day_review}
            added, prior_runs, prior_registrations = store.record_cohort_use(
                row, cohort, companions=companions)
            return {**record, **diagnostics, **review_result, "record_id": identity, "record_sha256": row.source, "added": added,
                    "retrieved_and_revalidated": list(parents),
                    "replayed_existing_phase": added == 0,
                    "prior_scored_runs_in_this_store": prior_runs,
                    "prior_distinct_registrations_in_this_store": prior_registrations}
        stored = store.get_learning(identity)
        if (stored is None or stored.content != encoded or stored.source != row.source
                or stored.topic != row.topic or stored.tags != row.tags or stored.evidence != row.evidence
                or stored.confidence != row.confidence):
            raise ValueError("Study prerequisite missing or changed")
        # The retrieved lesson supplies the frozen parameters for the later score.
        restored = json.loads(stored.content)
        if step == "fit":
            fit = restored["fit"]
        receipts.append(restored)
        parents.append(identity)
