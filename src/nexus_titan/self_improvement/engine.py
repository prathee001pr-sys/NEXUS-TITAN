"""Governed, local-first continuous learning and self-improvement foundation.

This module stores knowledge, research proposals, experiment evidence and versioned
skill metadata. It deliberately does NOT execute generated code, alter risk limits,
change permissions, or deploy changes without explicit human approval.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _required_text(value: str, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required.")
    return value.strip()


def _confidence(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError("confidence must be a finite number between 0 and 1.")
    return float(value)


@dataclass(frozen=True)
class LearningRecord:
    learning_id: str
    topic: str
    content: str
    source: str
    learned_at: str
    confidence: float
    evidence: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ImprovementProposal:
    proposal_id: str
    title: str
    description: str
    rationale: str
    expected_benefit: str
    risk_level: str
    status: str
    created_at: str


@dataclass(frozen=True)
class ExperimentResult:
    experiment_id: str
    proposal_id: str
    baseline_metric: float
    candidate_metric: float
    metric_name: str
    sample_size: int
    out_of_sample: bool
    safety_checks_passed: bool
    result: str
    recorded_at: str


@dataclass(frozen=True)
class SkillVersion:
    skill_id: str
    name: str
    version: int
    description: str
    instructions: str
    status: str
    approved_by: str
    created_at: str


class LearningStore:
    """SQLite persistence for learning artefacts and an append-only audit trail."""

    def __init__(self, db_path: str | Path = "data/titan_learning.db", *, read_only: bool = False):
        self.db_path = Path(db_path)
        self._read_only = read_only
        if read_only:
            self.db_path = self.db_path.resolve(strict=True)
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._initialize()

    @contextmanager
    def _connect(self):
        if self._read_only:
            conn = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True, timeout=10)
        else:
            conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            if not self._read_only:
                conn.execute("PRAGMA journal_mode=WAL")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS learnings (
                    learning_id TEXT PRIMARY KEY, topic TEXT NOT NULL, content TEXT NOT NULL,
                    source TEXT NOT NULL, learned_at TEXT NOT NULL, confidence REAL NOT NULL,
                    evidence TEXT NOT NULL, tags_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS proposals (
                    proposal_id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
                    rationale TEXT NOT NULL, expected_benefit TEXT NOT NULL, risk_level TEXT NOT NULL,
                    status TEXT NOT NULL, created_at TEXT NOT NULL, approved_by TEXT
                );
                CREATE TABLE IF NOT EXISTS experiments (
                    experiment_id TEXT PRIMARY KEY, proposal_id TEXT NOT NULL REFERENCES proposals(proposal_id),
                    baseline_metric REAL NOT NULL, candidate_metric REAL NOT NULL, metric_name TEXT NOT NULL,
                    sample_size INTEGER NOT NULL, out_of_sample INTEGER NOT NULL,
                    safety_checks_passed INTEGER NOT NULL, result TEXT NOT NULL, recorded_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_evolve_experiment_proposal ON experiments(proposal_id);
                CREATE TABLE IF NOT EXISTS skills (
                    skill_id TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL,
                    description TEXT NOT NULL, instructions TEXT NOT NULL, status TEXT NOT NULL,
                    approved_by TEXT NOT NULL, created_at TEXT NOT NULL,
                    PRIMARY KEY(skill_id, version)
                );
                CREATE TABLE IF NOT EXISTS audit_log (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL,
                    entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strategy_regime_evidence (
                    observation_id TEXT PRIMARY KEY, strategy_key TEXT NOT NULL, regime TEXT NOT NULL,
                    observations INTEGER NOT NULL, net_return_pct REAL NOT NULL,
                    max_drawdown_pct REAL NOT NULL, sharpe_ratio REAL, source TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS code_change_proposals (
                    change_id TEXT PRIMARY KEY, relative_path TEXT NOT NULL, rationale TEXT NOT NULL,
                    base_sha256 TEXT NOT NULL, candidate_sha256 TEXT NOT NULL, candidate_source TEXT NOT NULL,
                    status TEXT NOT NULL, created_at TEXT NOT NULL, reviewed_by TEXT
                );
                CREATE TABLE IF NOT EXISTS skill_drafts (
                    proposal_id TEXT PRIMARY KEY REFERENCES proposals(proposal_id),
                    canonical_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_learnings_topic ON learnings(topic);
                CREATE INDEX IF NOT EXISTS idx_learnings_recency ON learnings(learned_at DESC, learning_id DESC);
                CREATE INDEX IF NOT EXISTS idx_evolve_audit_lookup ON audit_log(event, entity_type, entity_id, audit_id);
                CREATE INDEX IF NOT EXISTS idx_proposals_status ON proposals(status);
                CREATE INDEX IF NOT EXISTS idx_strategy_regime ON strategy_regime_evidence(strategy_key, regime);
                CREATE INDEX IF NOT EXISTS idx_code_proposal_status ON code_change_proposals(status);
            """)

    def audit(self, event: str, entity_type: str, entity_id: str, details: dict[str, Any]) -> None:
        with self._connect() as db:
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       (event, entity_type, entity_id, json.dumps(details, sort_keys=True), _now()))

    def specialist_health(self, agent_ids: tuple[str, ...], *, window: int = 30) -> dict[str, Any]:
        """Bounded read-only operational diagnostics from existing local audit events.

        Counts describe execution health, not predictive accuracy or trading skill.
        Historical failures never disable a required specialist or change permissions.
        """
        if (type(agent_ids) is not tuple or not 1 <= len(agent_ids) <= 64
                or any(type(a) is not str or not a.strip() or len(a) > 128 for a in agent_ids)
                or len(set(agent_ids)) != len(agent_ids)
                or type(window) is not int or not 1 <= window <= 100):
            raise ValueError("Invalid specialist health scope")
        failure_statuses = {"ERROR", "PROVIDER_ERROR"}
        known_statuses = failure_statuses | {
            "IDLE", "COMPLETED", "LLM_SYNTHESIS_UNVERIFIED", "REVIEW_REQUIRED",
            "PROPOSED", "BLOCKED", "PROPOSED_FOR_REVIEW", "PROMOTION_BLOCKED",
            "RESEARCH_ONLY", "ELIGIBLE_FOR_REVIEW", "PASS", "INCOMPLETE_OR_FAILED",
            "CLEAR_WITHIN_CHECKED_SCOPE", "PROMOTED",
        }
        reports = {}
        with self._connect() as db:
            db.execute("BEGIN")
            for agent in agent_ids:
                rows = db.execute(
                    "SELECT audit_id, details_json FROM audit_log WHERE event='EVOLVE_AGENT_RUN' "
                    "AND entity_type='agent' AND entity_id=? ORDER BY audit_id DESC LIMIT ?",
                    (agent, window)).fetchall()
                counts = {}
                durations = []
                active = []
                completed_durations = []
                invalid = 0
                for row in rows:
                    try:
                        item = json.loads(row["details_json"])
                        status, duration = item["status"], item["duration_ms"]
                        if (type(status) is not str or status not in known_statuses
                                or type(duration) not in (float, int)
                                or not 0 <= duration <= 1e12 or not math.isfinite(duration)):
                            raise ValueError("Invalid audit event")
                    except (ValueError, TypeError, KeyError):
                        invalid += 1
                        continue
                    counts[status] = counts.get(status, 0) + 1
                    if status != "IDLE":
                        active.append(status)
                        durations.append(duration)
                    if status == "COMPLETED":
                        completed_durations.append(duration)
                streak = 0
                for status in active:
                    if status not in failure_statuses:
                        break
                    streak += 1
                errors = sum(counts.get(status, 0) for status in failure_statuses)
                durations.sort()
                p95 = durations[max(0, math.ceil(len(durations) * 0.95) - 1)] if durations else None
                health = ("EVIDENCE_INVALID" if invalid else
                          "REPEATED_FAILURE_REVIEW" if streak >= 3 else
                          "ERROR_REVIEW" if errors else
                          "NO_ACTIVE_HISTORY" if not active else "NO_RECORDED_ERROR_IN_WINDOW")
                # Compare like-labelled completed outcomes, not idle/error latency.
                # Workload size is not recorded, so this is a diagnostic, not proof
                # of a regression or a prediction of future failures.
                recent_median = previous_median = None
                latency_review = False
                if not invalid and len(completed_durations) >= 10:
                    recent_median = sorted(completed_durations[:5])[2]
                    previous_median = sorted(completed_durations[5:10])[2]
                    latency_review = (recent_median >= 2 * previous_median
                                      and recent_median - previous_median >= 100)
                # Pin the exact bounded input window without exposing raw audit text.
                evidence = [[row["audit_id"], hashlib.sha256(
                    row["details_json"].encode("utf-8")).hexdigest()] for row in rows]
                reports[agent] = {
                    "audit_window_sha256": _skill_digest(evidence),
                    "newest_audit_id": rows[0]["audit_id"] if rows else None,
                    "oldest_audit_id": rows[-1]["audit_id"] if rows else None,
                    "completed_latency_comparison": {
                        "recent_median_ms": recent_median,
                        "previous_median_ms": previous_median,
                        "sample_per_group": 5,
                        "review_required": latency_review,
                    },
                    "events": len(rows), "active_events": len(active),
                    "idle_events": counts.get("IDLE", 0), "invalid_events": invalid,
                    "status_counts": counts, "error_events": errors,
                    "consecutive_active_errors": streak,
                    "active_duration_p95_ms": p95,
                    "health": health,
                }
        backlog = []
        actions = {
            "EVIDENCE_INVALID": (0, "RECONCILE_AUDIT_HISTORY"),
            "REPEATED_FAILURE_REVIEW": (1, "REPRODUCE_REPEATED_FAILURE"),
            "ERROR_REVIEW": (2, "REPRODUCE_RECORDED_ERROR"),
            "NO_ACTIVE_HISTORY": (4, "COLLECT_SUPERVISED_OPERATIONAL_EVIDENCE"),
        }
        for agent, row in reports.items():
            if row["health"] in actions:
                priority, action = actions[row["health"]]
                backlog.append({"agent_id": agent, "priority": priority, "action": action,
                                "basis": row["health"]})
            if row["completed_latency_comparison"]["review_required"]:
                backlog.append({"agent_id": agent, "priority": 3,
                                "action": "PROFILE_MATCHED_WORKLOAD_BEFORE_OPTIMIZATION",
                                "basis": "COMPLETED_LATENCY_SHIFT"})
        backlog.sort(key=lambda item: (item["priority"], item["agent_id"], item["action"]))
        return {"schema": "titan.evolve.specialist-health.v1", "window_per_agent": window,
                "agents": reports, "research_review_backlog": backlog,
                "scope": "local operational audit; not predictive accuracy",
                "automatic_agent_mutation_authorized": False,
                "strategy_promotion_authorized": False, "live_trading_authorized": False}

    def checkpoint_specialist_review(self, agent_ids: tuple[str, ...], *,
                                     window: int = 30) -> dict[str, Any]:
        """Archive bounded review tasks as research memory, never as skill proposals.

        Content-addressed records make repeat inspection idempotent. A later
        audit event produces a new observation, not a rewrite of the previous
        evidence. No task is executed or marked resolved by this method.
        """
        report = self.specialist_health(agent_ids, window=window)
        records = []
        tasks = []
        for task in report["research_review_backlog"]:
            agent = task["agent_id"]
            observation = report["agents"][agent]
            body = {
                "schema": "titan.evolve.specialist-review-task.v1",
                "task": task, "window_per_agent": window,
                "observation": observation,
                "status": "UNTESTED_RESEARCH_REVIEW",
                "automatic_agent_mutation_authorized": False,
                "independent_test_verified": False,
                "strategy_promotion_authorized": False,
                "paper_order_authorized": False,
                "live_trading_authorized": False,
            }
            digest = _skill_digest(body)
            identity = "specialist-review:" + digest
            records.append(LearningRecord(
                identity, "evolve-specialist-review-task", _skill_json(body), digest,
                _now(), 0.0, "Local operational diagnostic; no tested improvement.",
                ("research-only", agent, task["action"])))
            tasks.append({"learning_id": identity, **task})
        added = self.add_learnings_once(records) if records else 0
        return {"schema": "titan.evolve.specialist-review-checkpoint.v1",
                "tasks": tasks, "new_records": added,
                "reused_records": len(tasks) - added,
                "automatic_agent_mutation_authorized": False,
                "strategy_promotion_authorized": False, "live_trading_authorized": False}

    def evaluate_specialist_error_review(self, learning_id: str) -> dict[str, Any]:
        """Compare the pinned error-review window with the first later fixed window.

        Uses local audit observations only. Different workloads or versions may
        explain a change in errors; this is not causal evidence or a skill test.
        A complete comparison is immutable; no repair or permission is applied.
        """
        prefix = "specialist-review:"
        if (type(learning_id) is not str or not learning_id.startswith(prefix)
                or len(learning_id) != len(prefix) + 64
                or any(c not in "0123456789abcdef" for c in learning_id[len(prefix):])):
            raise ValueError("Canonical specialist review ID required")
        flags = {
            "automatic_agent_mutation_authorized": False,
            "independent_test_verified": False,
            "strategy_promotion_authorized": False,
            "paper_order_authorized": False,
            "live_trading_authorized": False,
        }
        failure = {"ERROR", "PROVIDER_ERROR"}
        known = failure | {
            "IDLE", "COMPLETED", "LLM_SYNTHESIS_UNVERIFIED", "REVIEW_REQUIRED",
            "PROPOSED", "BLOCKED", "PROPOSED_FOR_REVIEW", "PROMOTION_BLOCKED",
            "RESEARCH_ONLY", "ELIGIBLE_FOR_REVIEW", "PASS", "INCOMPLETE_OR_FAILED",
            "CLEAR_WITHIN_CHECKED_SCOPE", "PROMOTED",
        }

        def summarize(rows):
            active = errors = 0
            pins = []
            for row in rows:
                raw = row["details_json"]
                if type(raw) is not str:
                    raise ValueError("Invalid specialist audit evidence")
                pins.append([row["audit_id"], hashlib.sha256(raw.encode("utf-8")).hexdigest()])
                item = json.loads(raw)
                if type(item) is not dict:
                    raise ValueError("Invalid specialist audit evidence")
                status, duration = item.get("status"), item.get("duration_ms")
                if (type(status) is not str or status not in known
                        or type(duration) not in (float, int)
                        or not 0 <= duration <= 1e12 or not math.isfinite(duration)):
                    raise ValueError("Invalid specialist audit evidence")
                active += status != "IDLE"
                errors += status in failure
            return {"events": len(rows), "active_events": active, "error_events": errors,
                    "audit_window_sha256": _skill_digest(pins),
                    "oldest_audit_id": min((r["audit_id"] for r in rows), default=None),
                    "newest_audit_id": max((r["audit_id"] for r in rows), default=None)}

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM learnings WHERE learning_id=?", (learning_id,)).fetchone()
            if (row is None or row["topic"] != "evolve-specialist-review-task"
                    or row["confidence"] != 0.0 or len(row["content"]) > 100000):
                raise ValueError("Specialist review task missing or invalid")
            body = json.loads(row["content"])
            if (type(body) is not dict or body.get("schema") != "titan.evolve.specialist-review-task.v1"
                    or body.get("status") != "UNTESTED_RESEARCH_REVIEW"
                    or any(body.get(key) is not value for key, value in flags.items())
                    or row["source"] != _skill_digest(body)
                    or learning_id != prefix + row["source"]):
                raise ValueError("Specialist review integrity mismatch")
            task, observation, window = body.get("task"), body.get("observation"), body.get("window_per_agent")
            if type(task) is not dict or type(observation) is not dict:
                raise ValueError("Invalid specialist review task")
            agent, action = task.get("agent_id"), task.get("action")
            if (type(agent) is not str or not agent.strip() or len(agent) > 128
                    or action not in ("REPRODUCE_REPEATED_FAILURE", "REPRODUCE_RECORDED_ERROR")
                    or json.loads(row["tags_json"]) != ["research-only", agent, action]
                    or type(window) is not int or not 1 <= window <= 100):
                raise ValueError("Only bounded error-review tasks can be compared")
            boundary = observation.get("newest_audit_id")
            if type(boundary) is not int or boundary < 1:
                raise ValueError("Invalid specialist review audit boundary")
            query = ("SELECT audit_id, details_json FROM audit_log WHERE event='EVOLVE_AGENT_RUN' "
                     "AND entity_type='agent' AND entity_id=? ")
            baseline_rows = db.execute(query + "AND audit_id<=? ORDER BY audit_id DESC LIMIT ?",
                                       (agent, boundary, window)).fetchall()
            baseline = summarize(baseline_rows)
            if any(observation.get(key) != value for key, value in baseline.items()):
                raise ValueError("Pinned specialist audit window changed")
            if not baseline["error_events"]:
                raise ValueError("Error review has no baseline error")
            later_rows = db.execute(query + "AND audit_id>? ORDER BY audit_id ASC LIMIT ?",
                                    (agent, boundary, window)).fetchall()
            # Digest ordering follows the health report's descending audit order.
            later = summarize(list(reversed(later_rows)))
            result = {
                "schema": "titan.evolve.specialist-error-review.v1",
                "task_id": learning_id, "task_sha256": row["source"], "agent_id": agent,
                "window_per_agent": window, "baseline": baseline, "later": later,
                "minimum_active_events_per_window": 5,
                "scope": "local error-rate comparison; workload and causality unverified",
                **flags,
            }
            identity = "specialist-error-review:" + _skill_digest([learning_id, result["schema"]])
            if len(later_rows) < window:
                if db.execute("SELECT 1 FROM learnings WHERE learning_id=?", (identity,)).fetchone():
                    raise ValueError("Previously recorded specialist review window is incomplete")
                return {**result, "disposition": "AWAITING_FIXED_WINDOW", "record_id": None, "added": False}
            if min(baseline["active_events"], later["active_events"]) < 5:
                disposition = "INSUFFICIENT_ACTIVE_EVIDENCE"
            else:
                left = baseline["error_events"] * later["active_events"]
                right = later["error_events"] * baseline["active_events"]
                disposition = ("LOWER_OBSERVED_ERROR_RATE" if right < left else
                               "HIGHER_OBSERVED_ERROR_RATE" if right > left else "UNCHANGED_ERROR_RATE")
            result["disposition"] = disposition
            record = LearningRecord(identity, "evolve-specialist-error-review", _skill_json(result),
                                    _skill_digest(result), _now(), 0.0,
                                    "Local retrospective operational comparison; no causal improvement claim.",
                                    ("research-only", agent, disposition))
            added = self._checkpoint_records(db, [record])
            return {**result, "record_id": identity, "added": bool(added)}

    def add_learning(self, record: LearningRecord) -> None:
        with self._connect() as db:
            self._insert_learning(db, record)

    @staticmethod
    def _insert_learning(db, record):
        db.execute("INSERT INTO learnings VALUES(?,?,?,?,?,?,?,?)", (
            record.learning_id, record.topic, record.content, record.source, record.learned_at,
            record.confidence, record.evidence, json.dumps(record.tags)))
        db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                   ("LEARNING_RECORDED", "learning", record.learning_id,
                    json.dumps({"topic": record.topic, "confidence": record.confidence}), _now()))

    def add_learnings_once(self, records: list[LearningRecord]) -> int:
        """Atomically checkpoint a small research batch. Reject rewritten evidence."""
        if len(records) > 1000:
            raise ValueError("Observation batch exceeds budget")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._checkpoint_records(db, records)

    def _checkpoint_records(self, db, records):
        added = 0
        for record in records:
            previous = db.execute("SELECT * FROM learnings WHERE learning_id=?",
                                  (record.learning_id,)).fetchone()
            if previous is None:
                self._insert_learning(db, record)
                added += 1
            elif (previous["topic"], previous["content"], previous["source"],
                  previous["confidence"], previous["evidence"], json.loads(previous["tags_json"])) != (
                    record.topic, record.content, record.source, record.confidence,
                    record.evidence, list(record.tags)):
                raise ValueError("Research identity already contains different evidence")
        return added

    @staticmethod
    def _trial_rows(record, trial):
        """Bind a reproducible comparison to immutable, non-promotable evidence."""
        if (record.confidence != 0 or "no-promotion" not in record.tags
                or record.source != _skill_digest(json.loads(record.content))
                or record.topic not in {"agent-evaluation", "fo-synthetic-closed-order-v1"}):
            raise ValueError("Invalid diagnostic trial source")
        if (type(trial["samples"]) is not int or not 1 <= trial["samples"] <= 100000
                or any(type(trial[k]) not in (int, float) or not math.isfinite(trial[k])
                       for k in ("before", "after"))):
            raise ValueError("Invalid diagnostic trial metrics")
        body = {"schema": "titan.evolve.diagnostic-trial.v1", "learning_id": record.learning_id,
                "source_sha256": record.source, "trial": trial}
        digest = _skill_digest(body)
        identity = "diagnostic-trial:" + digest
        proposal = (identity, trial["title"], trial["hypothesis"], _skill_json(body),
                    "Independent replication before any change", "MEDIUM", "RESEARCH_ONLY")
        # A fixed recipe may record only one result for a given parent.
        # Changed results cannot appear as a second independent experiment.
        slot = (_skill_digest([trial["parent_proposal_id"], trial["replay"]["schema"]])
                if "parent_proposal_id" in trial else digest)
        if "diagnosis_ids" in trial:
            evidence = json.loads(record.content)
            slot = _skill_digest([evidence["findings"]["schema"], evidence["cohort_sha256"], trial["metric"]])
        experiment = ("diagnostic-result:" + slot, identity, trial["before"], trial["after"],
                      trial["metric"], trial["samples"], 0, 0, "REJECT" if trial["reasons"] else "REVIEW")
        return proposal, experiment

    @staticmethod
    def _check_trial(db, proposal, experiment):
        stored = db.execute("""SELECT proposal_id,title,description,rationale,expected_benefit,
                             risk_level,status,approved_by FROM proposals WHERE proposal_id=?""",
                            (proposal[0],)).fetchone()
        results = db.execute("""SELECT experiment_id,proposal_id,baseline_metric,candidate_metric,
                              metric_name,sample_size,out_of_sample,safety_checks_passed,result
                              FROM experiments WHERE proposal_id=? LIMIT 2""", (proposal[0],)).fetchall()
        if stored is None and not results:
            return False
        if (stored is None or tuple(stored) != (*proposal, None) or len(results) != 1
                or tuple(results[0]) != experiment):
            raise ValueError("Diagnostic trial evidence changed")
        return True

    def _record_trials(self, db, record, trials):
        for trial in trials:
            for prior_id in trial.get("diagnosis_ids", ()):
                parent, _ = self._review_trial(db, prior_id)
                if (parent["result"] != "REJECT" or "diagnosis_ids" in parent["trial"]):
                    raise ValueError("Expected an existing rejected diagnosis")
            proposal, experiment = self._trial_rows(record, trial)
            if self._check_trial(db, proposal, experiment):
                continue
            if "diagnosis_ids" in trial and db.execute(
                    "SELECT 1 FROM experiments WHERE experiment_id=?", (experiment[0],)).fetchone():
                raise ValueError("Session cohort already recorded with different results or lineage")
            timestamp = _now()
            db.execute("INSERT INTO proposals VALUES(?,?,?,?,?,?,?,?,NULL)", (*proposal, timestamp))
            db.execute("INSERT INTO experiments VALUES(?,?,?,?,?,?,?,?,?,?)", (*experiment, timestamp))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       ("DIAGNOSTIC_TRIAL_RECORDED", "proposal", proposal[0],
                        _skill_json({"learning_id": record.learning_id, "result": experiment[-1]}), timestamp))

    def diagnostic_trial_review(self, proposal_id: str) -> dict:
        """Read source, proposal and comparison in one SQLite snapshot."""
        with self._connect() as db:
            db.execute("BEGIN")
            return self._review_trial(db, proposal_id)[0]

    def _review_trial(self, db, proposal_id, *, root_only=False, allow_session=True):
        row = db.execute("SELECT rationale FROM proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
        if row is None or len(row[0]) > 64000:
            raise ValueError("Diagnostic proposal unavailable")
        body = json.loads(row[0])
        source = db.execute("SELECT * FROM learnings WHERE learning_id=?", (body["learning_id"],)).fetchone()
        if source is None:
            raise ValueError("Diagnostic source unavailable")
        record = LearningRecord(source["learning_id"], source["topic"], source["content"], source["source"],
                                source["learned_at"], source["confidence"], source["evidence"],
                                tuple(json.loads(source["tags_json"])))
        proposal, experiment = self._trial_rows(record, body["trial"])
        if proposal[0] != proposal_id or not self._check_trial(db, proposal, experiment):
            raise ValueError("Diagnostic proposal integrity mismatch")
        if "diagnosis_ids" in body["trial"]:
            if root_only or not allow_session:
                raise ValueError("Nested session trials are not supported")
            for prior_id in body["trial"]["diagnosis_ids"]:
                parent, _ = self._review_trial(db, prior_id, allow_session=False)
                if parent["result"] != "REJECT":
                    raise ValueError("Invalid diagnosis lineage")
        if "parent_proposal_id" in body["trial"]:
            if root_only:
                raise ValueError("Nested calibration trials are not supported")
            parent, _ = self._review_trial(db, body["trial"]["parent_proposal_id"], root_only=True)
            if parent["learning_id"] != record.learning_id:
                raise ValueError("Mismatched trial source")
        return {**body, "result": experiment[-1], "independent_evidence_count": 0,
                "human_review_required": True, "independent_test_verified": False,
                "strategy_promotion_authorized": False, "weight_change_authorized": False}, record

    def checkpoint_calibration_trials(self, comparisons):
        """Commit a complete bounded replay or none. Always diagnostic, even on a gain."""
        if not 1 <= len(comparisons) <= 5:
            raise ValueError("One to five calibration comparisons required")
        receipts = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for parent_id, replay in comparisons.items():
                parent, record = self._review_trial(db, parent_id, root_only=True)
                if (record.topic != "agent-evaluation" or parent["result"] != "REJECT"
                        or parent["trial"]["title"] != "Check analyst confirmation in " + replay["regime"]
                        or replay["schema"] != "titan.analyst.calibration-replay.v1"
                        or replay["source"] != "SYNTHETIC" or replay["independent_market_validation"] is not False):
                    raise ValueError("Calibration parent or simulation boundary mismatch")
                summary = replay["stress"]["summary"]
                trial = {"parent_proposal_id": parent_id, "replay": replay,
                         "title": "Recalibrate confirmed calls in " + replay["regime"],
                         "hypothesis": "Resolved confirmed calls reduce calibration error at identical coverage.",
                         "metric": "stress_opportunity_brier_lower_is_better",
                         "samples": summary["after"]["eligible"],
                         "before": summary["before"]["opportunity_brier"],
                         "after": summary["after"]["opportunity_brier"], "reasons": replay["reasons"]}
                proposal, experiment = self._trial_rows(record, trial)
                added = not self._check_trial(db, proposal, experiment)
                if added:
                    self._record_trials(db, record, [trial])
                receipts.append({"proposal_id": proposal[0], "parent_id": parent_id,
                                 "added": added, "result": experiment[-1]})
        return receipts

    def checkpoint_closed_trials(self, records, trials):
        if len(records) != len(trials) or len(records) > 1000:
            raise ValueError("Closed trial batch mismatch or too large")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            added = self._checkpoint_records(db, records)
            for record, trial in zip(records, trials, strict=True):
                self._record_trials(db, record, [trial])
        return added, [self._trial_rows(r, t)[0][0] for r, t in zip(records, trials, strict=True)]

    def record_cohort_use(self, record: LearningRecord, cohort_sha256: str, *, companions=(), trials=()):
        """Commit a research receipt, bounded derived lessons and repeat-use count atomically."""
        if len(companions) > 16:
            raise ValueError("Companion learning batch exceeds budget")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            added = self._checkpoint_records(db, [record])
            self._checkpoint_records(db, companions)
            self._record_trials(db, record, trials)
            db.execute("""CREATE TABLE IF NOT EXISTS research_cohort_use(
                cohort_sha256 TEXT NOT NULL, learning_id TEXT NOT NULL REFERENCES learnings(learning_id),
                runs INTEGER NOT NULL CHECK(runs > 0), PRIMARY KEY(cohort_sha256, learning_id))""")
            prior = db.execute("SELECT COALESCE(SUM(runs),0), COUNT(*) FROM research_cohort_use "
                               "WHERE cohort_sha256=?", (cohort_sha256,)).fetchone()
            db.execute("INSERT INTO research_cohort_use VALUES(?,?,1) "
                       "ON CONFLICT(cohort_sha256,learning_id) DO UPDATE SET runs=runs+1",
                       (cohort_sha256, record.learning_id))
            return added, prior[0], prior[1]

    def get_learning(self, learning_id: str) -> LearningRecord | None:
        """Retrieve one exact observation without a relevance or recency cutoff."""
        with self._connect() as db:
            row = db.execute("SELECT * FROM learnings WHERE learning_id=?", (learning_id,)).fetchone()
        if row is None:
            return None
        tags = json.loads(row["tags_json"])
        if type(tags) is not list or any(type(tag) is not str for tag in tags):
            raise ValueError("Learning record tags invalid")
        return LearningRecord(row["learning_id"], row["topic"], row["content"], row["source"],
                              row["learned_at"], row["confidence"], row["evidence"], tuple(tags))

    def checkpoint_agent_evaluation(self, report: dict) -> dict:
        """Keep a content-addressed research diagnosis, never a skill or approval."""
        if (report["schema"] != "titan.agent-evaluation.offline.v2"
                or report["source"] not in ("SYNTHETIC", "USER_SUPPLIED_UNVERIFIED")
                or any(report.get(key) is not False for key in (
                    "weight_change_authorized", "strategy_promotion_authorized",
                    "paper_order_authorized", "live_trading_authorized", "real_market_data_verified"))
                or type(report.get("broker_orders_transmitted")) is not int
                or report["broker_orders_transmitted"] != 0
                or report["evolve"]["status"] != "FIXED_SYNTHETIC_CYCLE_PASSED"
                or len(report["risk"]) != 9 or len(report["consensus"]) != 20
                or not all(case["passed"] is True for case in report["risk"] + report["consensus"])):
            raise ValueError("Incomplete offline evaluation")
        archive = report["archived_forecasts"]
        findings = {}
        for regime, row in report["market"].items():
            result = row["selective_review"]
            challenge = (report["synthetic_challenge"] or {}).get(regime)
            reasons = set(result["reasons"])
            if challenge:
                reasons.update(challenge["reasons"])
            findings[regime] = {
                "reasons": sorted(reasons),
                "next_review": ("REVIEW_COVERAGE" if "COVERAGE_LOSS" in reasons else
                                "REVIEW_CALIBRATION" if "MATCHED_CALIBRATION_REGRESSION" in reasons else
                                "COLLECT_MORE_EVIDENCE" if reasons else "INDEPENDENT_REPLAY_REQUIRED"),
                "eligible": result["previous"]["eligible"],
                "retained": result["selective"]["scored"],
                "previous_brier": result["previous_brier"],
                "selective_brier": result["selective_brier"],
                "filter_only_brier": result["filter_only_brier"],
            }
        body = {"schema": "titan.evolve.agent-evaluation.v1", "source": report["source"],
                "cohort_sha256": report["cohort_sha256"], "findings": findings,
                "forecast_sha256": archive["performance"]["input_sha256"] if archive else None,
                "forecast_review": archive["adaptive"]["mixture_review"] if archive else None,
                "consensus": archive["consensus"] if archive else None,
                "independent_evidence_count": 0, "human_review_required": True,
                "weight_change_authorized": False, "strategy_promotion_authorized": False,
                "paper_order_authorized": False, "live_trading_authorized": False}
        trials = []
        benchmark = report.get("frozen_benchmark")
        if benchmark is not None:
            if (report["source"] != "SYNTHETIC" or benchmark["source"] != "SYNTHETIC"
                    or benchmark["independent_market_validation"] is not False
                    or benchmark["strategy_promotion_authorized"] is not False
                    or benchmark["weight_change_authorized"] is not False):
                raise ValueError("Invalid benchmark authority")
            body["benchmark_sha256"] = _skill_digest(benchmark)
            body["benchmark_cohort"] = benchmark["cohort_sha256"]
            for regime, results in sorted(benchmark["regimes"].items()):
                summary = results["summary"]
                trials.append({"title": f"Check analyst confirmation in {regime}",
                               "hypothesis": "Filter opposing moves only on persistent paths and shrink noisy confidence.",
                               "metric": "opportunity_brier_lower_is_better",
                               "before": summary["before"]["opportunity_brier"],
                               "after": summary["after"]["opportunity_brier"],
                               "samples": summary["after"]["eligible"],
                               "reasons": results["rejection_reasons"],
                               "after_cost_delta_paise": summary["after"]["net_paise"] - summary["before"]["net_paise"],
                               "baseline_commit": benchmark["baseline_commit"]})
        return self._checkpoint_agent_trials(body, trials)

    def _checkpoint_agent_trials(self, body, trials):
        digest = _skill_digest(body)
        identity = "agent-evaluation:" + digest
        record = LearningRecord(identity, "agent-evaluation", _skill_json(body), digest,
                                _now(), 0.0, "Offline diagnostics for human review.",
                                ("research-only", "no-promotion", body["source"]))
        added, prior, _ = self.record_cohort_use(record, body["cohort_sha256"], trials=trials)
        return {"learning_id": identity, "added": bool(added), "previous_cohort_runs": prior,
                "trial_ids": [self._trial_rows(record, trial)[0][0] for trial in trials],
                "independent_evidence_count": 0}

    def checkpoint_session_experiment(self, result, prior_ids=()):
        """Keep matched outcomes and their frozen rule as a non-promotable trial."""
        if (result.get("schema") != "titan.fo.session-experiment.v1"
                or result.get("status") != "EVALUATED"
                or result.get("source") not in ("SYNTHETIC", "USER_SUPPLIED_UNVERIFIED")
                or any(result.get(k) is not False for k in (
                    "independent_market_validation", "operational_acceptance", "strategy_promotion_authorized",
                    "weight_change_authorized", "paper_order_authorized", "live_trading_authorized"))
                or result["policy_sha256"] != _skill_digest(result["rules"])
                or not result["trained_through"] < result["embargo"] < result["first_test"]
                or len(prior_ids) > 25 or len(prior_ids) != len(set(prior_ids))
                or len(_skill_json(result)) > 48000):
            raise ValueError("Invalid session experiment or authority")
        scores = result["scores"]
        base, candidate = scores["confirmation"], scores["learned"]
        if (set(scores) != {"cash", "prior_guard", "fixed_persistent", "confirmation", "calibration_only",
                           "previous_calibration", "fixed_half", "learned"}
                or any(s["opportunities"] != base["opportunities"] or not
                       0 <= s["false_signals"] <= s["nonflat_calls"] <= s["calls"] <= base["opportunities"]
                       or s["net_correct"] != s["nonflat_calls"] - 2*s["false_signals"]
                       for s in scores.values())
                or scores["cash"]["calls"] or any(scores["cash"]["net_bps"].values())
                or scores["calibration_only"]["net_bps"] != base["net_bps"]
                or candidate["calls"] > base["calls"]
                or not result["reasons"] and any(
                    candidate["net_bps"][c] <= max(s["net_bps"][c] for k,s in scores.items() if k != "learned")
                    for c in ("2", "5", "10"))
                or base["false_signals"] - candidate["false_signals"] != result["avoided_errors"]
                or candidate["net_correct"] - base["net_correct"] != result["avoided_errors"] - result["lost_correct"]):
            raise ValueError("Session outcomes do not reconcile")
        body = {"schema": "titan.evolve.agent-evaluation.v1", "source": result["source"],
                "cohort_sha256": result["cohort_sha256"], "findings": result,
                "independent_evidence_count": 0, "human_review_required": True,
                "weight_change_authorized": False, "strategy_promotion_authorized": False,
                "paper_order_authorized": False, "live_trading_authorized": False}
        trial = {"title": "Test historical regime edge after costs",
                 "hypothesis": "Removing unsupported regimes reduces repeated errors and beats fixed calls and cash.",
                 "metric": "net_bps_at_5bps", "before": base["net_bps"]["5"],
                 "after": candidate["net_bps"]["5"], "samples": base["opportunities"],
                 "reasons": result["reasons"], "policy_sha256": result["policy_sha256"],
                 "diagnosis_ids": sorted(prior_ids)}
        trials = [trial]
        calibrated = scores["calibration_only"]
        if calibrated["opportunity_brier"] is not None:
            if (calibrated["calls"] != base["calls"] or calibrated["net_correct"] != base["net_correct"]
                    or calibrated["false_signals"] != base["false_signals"]):
                raise ValueError("Calibration must preserve the decision cohort")
            trials.append(dict(trial, title="Recalibrate confirmed calls without dropping targets",
                               hypothesis="Prior context reliability improves Brier at matched coverage.",
                               metric="opportunity_brier_lower_is_better",
                               before=base["opportunity_brier"], after=calibrated["opportunity_brier"],
                               reasons=result["calibration_only_reasons"]))
        return self._checkpoint_agent_trials(body, trials)

    def agent_evaluation_review(self, learning_id: str) -> dict:
        record = self.get_learning(learning_id)
        if (record is None or record.topic != "agent-evaluation" or record.confidence != 0
                or len(record.content) > 64000):
            raise ValueError("Missing or invalid evaluation evidence")
        body = json.loads(record.content)
        if (type(body) is not dict or body.get("schema") != "titan.evolve.agent-evaluation.v1"
                or record.content != _skill_json(body) or record.source != _skill_digest(body)
                or learning_id != "agent-evaluation:" + record.source
                or record.tags != ("research-only", "no-promotion", body.get("source"))
                or body.get("independent_evidence_count") != 0 or body.get("human_review_required") is not True
                or any(body.get(key) is not False for key in (
                    "weight_change_authorized", "strategy_promotion_authorized",
                    "paper_order_authorized", "live_trading_authorized"))):
            raise ValueError("Evaluation evidence integrity mismatch")
        return body

    def market_analyst_lineage(self, learning_id: str) -> dict[str, Any]:
        """Read a bounded v2 fit/validate/audit evidence graph in one snapshot.

        Verify local content and parent identities; this is not authentication
        of market data, a skill evidence approval, or a trading permission.
        """
        def sha(value):
            return (type(value) is str and len(value) == 64
                    and all(c in "0123456789abcdef" for c in value))

        if not sha(learning_id):
            raise ValueError("Canonical Market Analyst learning ID required")
        phases = ("fit", "validate", "audit")
        schema = "titan.fo.market-analyst-study.v2"

        def read(db, identity):
            row = db.execute("SELECT * FROM learnings WHERE learning_id=?", (identity,)).fetchone()
            if (row is None or row["topic"] != "fo-market-analyst-study"
                    or row["confidence"] != 0.0 or len(row["content"]) > 2_000_000):
                raise ValueError("Market Analyst lineage record missing or invalid")
            body = json.loads(row["content"])
            if type(body) is not dict:
                raise ValueError("Invalid Market Analyst lineage body")
            phase, profile = body.get("phase"), body.get("profile")
            parents, dates = body.get("parent_ids"), body.get("dates")
            pins = [body.get(key) for key in ("protocol_sha256", "source_sha256", "cohort_sha256")]
            if (body.get("schema") != schema or phase not in phases
                    or profile not in ("NIFTY", "BANKNIFTY")
                    or not all(sha(pin) for pin in pins)
                    or type(parents) is not list or len(parents) != phases.index(phase)
                    or not all(sha(parent) for parent in parents)
                    or len(set(parents + [identity])) != len(parents) + 1
                    or type(dates) is not list or not 1 <= len(dates) <= 64
                    or any(type(day) is not str or len(day) != 10
                           or date.fromisoformat(day).isoformat() != day for day in dates)
                    or dates != sorted(set(dates))
                    or any(body.get(flag) is not False for flag in (
                        "independent_test_verified", "strategy_promotion_authorized",
                        "paper_order_authorized", "live_trading_authorized"))
                    or type(body.get("broker_orders_transmitted")) is not int
                    or body["broker_orders_transmitted"] != 0
                    or json.loads(row["tags_json"]) != ["research-only", phase, profile]
                    or row["source"] != _skill_digest(body)
                    or identity != _skill_digest([schema, pins[0], profile, pins[1], phase])):
                raise ValueError("Market Analyst lineage integrity mismatch")
            return body

        def no_authority(body):
            return (all(body.get(flag) is False for flag in (
                        "independent_test_verified", "strategy_promotion_authorized",
                        "paper_order_authorized", "live_trading_authorized"))
                    and type(body.get("broker_orders_transmitted")) is int
                    and body["broker_orders_transmitted"] == 0)

        def linked_reviews(db, root, nodes):
            """Resolve both atomically stored derived reviews by semantic identity."""
            if root["phase"] != "audit":
                return []
            fit, validation, audit = nodes
            cohorts = [node["cohort_sha256"] for node in nodes]
            dispositions = ("REJECT", "FURTHER_PRIVATE_RESEARCH_ONLY", "INSUFFICIENT_EVIDENCE")
            result = []
            for kind in ("learning-review", "day-robustness"):
                review_schema = "titan.fo.market-analyst-" + kind + ".v1"
                topic = "fo-market-analyst-" + kind
                identity = _skill_digest([review_schema, root["protocol_sha256"], root["profile"], *cohorts])
                row = db.execute("SELECT * FROM learnings WHERE learning_id=?", (identity,)).fetchone()
                if (row is None or row["topic"] != topic or row["confidence"] != 0.0
                        or len(row["content"]) > 2_000_000):
                    raise ValueError("Market Analyst linked review missing or invalid")
                body = json.loads(row["content"])
                if (type(body) is not dict or body.get("schema") != review_schema
                        or body.get("profile") != root["profile"]
                        or body.get("protocol_sha256") != root["protocol_sha256"]
                        or body.get("fit_cohort_sha256") != fit["cohort_sha256"]
                        or not no_authority(body) or row["source"] != _skill_digest(body)):
                    raise ValueError("Market Analyst linked review integrity mismatch")
                phase_key = "comparisons" if kind == "learning-review" else "phases"
                phases = body.get(phase_key)
                if (type(phases) is not dict or set(phases) != {"validate", "audit"}
                        or any(type(phases[name]) is not dict
                               or phases[name].get("cohort_sha256") != node["cohort_sha256"]
                               for name, node in (("validate", validation), ("audit", audit)))):
                    raise ValueError("Market Analyst linked review cohort mismatch")
                if kind == "learning-review":
                    verdict = body.get("calibration_disposition")
                    abstention = body.get("abstention_disposition")
                    if verdict not in dispositions or abstention not in dispositions or abstention != root.get("disposition"):
                        raise ValueError("Market Analyst linked review disposition mismatch")
                    tags = ["research-only", root["profile"], verdict, abstention]
                    summary = {"calibration_disposition": verdict, "abstention_disposition": abstention}
                else:
                    verdict = body.get("disposition")
                    if verdict not in dispositions:
                        raise ValueError("Market Analyst linked review disposition mismatch")
                    for name, node in (("validate", validation), ("audit", audit)):
                        days = phases[name].get("days")
                        if type(days) is not dict or set(days) != set(node["dates"]):
                            raise ValueError("Market Analyst linked review dates mismatch")
                    tags = ["research-only", root["profile"], verdict]
                    summary = {"daily_disposition": verdict}
                    # Older v2 receipts predate the optional meta-learning diagnostic.
                    meta = body.get("meta_learning")
                    if meta is not None:
                        if (type(meta) is not dict or not no_authority(meta)
                                or meta.get("schema") != "titan.fo.market-analyst-meta-learning.v1"
                                or meta.get("validation_cohort_sha256") != cohorts[1]
                                or meta.get("audit_cohort_sha256") != cohorts[2]
                                or meta.get("disposition") not in (*dispositions, "BASELINE_RETAINED")
                                or meta.get("selected_method") not in (None, "neutral", "pooled", "rule", "fitted")):
                            raise ValueError("Market Analyst linked meta-learning mismatch")
                        summary["meta_learning_disposition"] = meta["disposition"]
                        summary["selected_method"] = meta["selected_method"]
                if json.loads(row["tags_json"]) != tags:
                    raise ValueError("Market Analyst linked review tags mismatch")
                result.append({"learning_id": identity, "content_sha256": row["source"],
                               "kind": kind, **summary})
            return result

        with self._connect() as db:
            db.execute("BEGIN")
            root = read(db, learning_id)
            ids = root["parent_ids"] + [learning_id]
            nodes = []
            previous_end = None
            for index, identity in enumerate(ids):
                body = root if identity == learning_id else read(db, identity)
                if (body["phase"] != phases[index] or body["parent_ids"] != ids[:index]
                        or any(body[key] != root[key] for key in (
                            "profile", "source_sha256", "protocol_sha256"))
                        or (previous_end is not None and body["dates"][0] <= previous_end)):
                    raise ValueError("Market Analyst lineage chronology or parent mismatch")
                previous_end = body["dates"][-1]
                nodes.append({"learning_id": identity, "phase": body["phase"],
                              "cohort_sha256": body["cohort_sha256"], "dates": body["dates"]})
            reviews = linked_reviews(db, root, nodes)
        return {
            "schema": "titan.fo.market-analyst-lineage.v1",
            "root_id": learning_id, "profile": root["profile"],
            "source_sha256": root["source_sha256"], "protocol_sha256": root["protocol_sha256"],
            "nodes": nodes,
            "linked_reviews": reviews,
            "review_links": [{"parent_id": node["learning_id"], "child_id": review["learning_id"]}
                             for review in reviews for node in nodes],
            "edges": [{"parent_id": parent, "child_id": node["learning_id"]}
                      for index, node in enumerate(nodes) for parent in ids[:index]],
            "local_lineage_consistent": True, "independent_test_verified": False,
            "strategy_promotion_authorized": False, "paper_order_authorized": False,
            "live_trading_authorized": False, "broker_orders_transmitted": 0,
        }

    def list_learnings(self, topic: str | None = None, limit: int = 100) -> list[LearningRecord]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        with self._connect() as db:
            if topic:
                rows = db.execute("SELECT * FROM learnings WHERE topic=? ORDER BY learned_at DESC LIMIT ?", (topic, limit)).fetchall()
            else:
                rows = db.execute("SELECT * FROM learnings ORDER BY learned_at DESC LIMIT ?", (limit,)).fetchall()
        return [LearningRecord(r["learning_id"], r["topic"], r["content"], r["source"], r["learned_at"],
                               r["confidence"], r["evidence"], tuple(json.loads(r["tags_json"]))) for r in rows]

    def search_learnings(self, query: str, limit: int = 25) -> list[LearningRecord]:
        """Simple local text retrieval across topic, content, source and tags."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer.")
        term = _required_text(query, "query").casefold()
        if len(term) > 1000 or limit > 1000:
            raise ValueError("Memory search query and result limit are bounded to 1000.")
        matches = []
        # Preserve Unicode casefold, cross-field matching and chronological order.
        # Avoid allocating a LearningRecord for each non-matching row.
        # Local research memory is untrusted evidence, not a permission source.
        with self._connect() as db:
            rows = db.execute("SELECT * FROM learnings ORDER BY learned_at DESC, learning_id DESC")
            for row in rows:
                tags = tuple(json.loads(row["tags_json"]))
                if term in " ".join((row["topic"], row["content"], row["source"], *tags)).casefold():
                    matches.append(LearningRecord(
                        row["learning_id"], row["topic"], row["content"], row["source"],
                        row["learned_at"], row["confidence"], row["evidence"], tags))
                    if len(matches) >= limit:
                        break
        return matches


def _skill_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _skill_digest(value):
    return hashlib.sha256(_skill_json(value).encode("utf-8")).hexdigest()


def _skill_evidence(db, ids):
    snapshots = []
    for identity in ids:
        row = db.execute("SELECT * FROM learnings WHERE learning_id=?", (identity,)).fetchone()
        if row is None:
            raise ValueError("Skill evidence record is missing.")
        if identity.startswith("agent-evaluation:") or "no-promotion" in json.loads(row["tags_json"]):
            raise ValueError("Diagnostic memory cannot be used as skill evidence.")
        snapshots.append({"learning_id": identity, "sha256": _skill_digest(dict(row))})
    return snapshots


class TitanEvolveEngine:
    """Orchestrates evidence-based learning, experiments and human-gated promotion."""

    def __init__(self, store: LearningStore | None = None):
        self.store = store or LearningStore()

    def learn(self, topic: str, content: str, source: str, evidence: str,
              confidence: float, tags: list[str] | tuple[str, ...] = ()) -> LearningRecord:
        record = self.prepare_learning(topic, content, source, evidence, confidence, tags)
        self.store.add_learning(record)
        return record

    @staticmethod
    def prepare_learning(topic: str, content: str, source: str, evidence: str,
                         confidence: float, tags: list[str] | tuple[str, ...] = ()) -> LearningRecord:
        return LearningRecord(str(uuid.uuid4()), _required_text(topic, "topic"),
                              _required_text(content, "content"), _required_text(source, "source"),
                              _now(), _confidence(confidence), _required_text(evidence, "evidence"),
                              tuple(_required_text(t, "tag") for t in tags))

    def capture_post_mortem(self, report: Any) -> LearningRecord:
        """Convert an existing trade post-mortem into a traceable learning memory.

        The source report remains the evidence; the generated insight is explicitly
        labelled heuristic and is not treated as a proven trading rule.
        """
        required = ("strategy_name", "total_trades", "net_realized_pnl",
                    "primary_leakage_source", "actionable_recommendation")
        if any(not hasattr(report, field) for field in required):
            raise ValueError("report is not a compatible post-mortem report.")
        evidence = (f"Heuristic post-mortem; trades={report.total_trades}; "
                    f"net_pnl={report.net_realized_pnl}; leakage={report.primary_leakage_source}")
        return self.learn(
            topic="trade-review",
            content=(f"Strategy {report.strategy_name}: {report.actionable_recommendation}"),
            source=f"post_mortem:{report.strategy_name}",
            evidence=evidence,
            confidence=0.60,
            tags=("post-mortem", str(report.primary_leakage_source)),
        )

    def propose_improvement(self, title: str, description: str, rationale: str,
                            expected_benefit: str, risk_level: str = "MEDIUM") -> ImprovementProposal:
        risk = _required_text(risk_level, "risk_level").upper()
        if risk not in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}:
            raise ValueError("risk_level must be LOW, MEDIUM, HIGH, or CRITICAL.")
        proposal = ImprovementProposal(str(uuid.uuid4()), _required_text(title, "title"),
            _required_text(description, "description"), _required_text(rationale, "rationale"),
            _required_text(expected_benefit, "expected_benefit"), risk, "PROPOSED", _now())
        with self.store._connect() as db:
            db.execute("INSERT INTO proposals(proposal_id,title,description,rationale,expected_benefit,risk_level,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                       (proposal.proposal_id, proposal.title, proposal.description, proposal.rationale,
                        proposal.expected_benefit, proposal.risk_level, proposal.status, proposal.created_at))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       ("IMPROVEMENT_PROPOSED", "proposal", proposal.proposal_id,
                        json.dumps({"risk_level": risk}), _now()))
        return proposal

    def propose_skill_draft(self, name: str, description: str, instructions: str,
                            rationale: str, evidence_ids=()) -> tuple[ImprovementProposal, bool]:
        """Persist a bounded, immutable skill candidate with memory provenance.

        Evidence is context only, not proof of improvement or authorization.
        Identical drafts reuse a proposal, including rejected/promoted proposals.
        """
        fields = {"name": name, "description": description, "instructions": instructions,
                  "rationale": rationale}
        limits = {"name": 200, "description": 4000, "instructions": 16000, "rationale": 4000}
        for key, value in fields.items():
            if type(value) is not str or len(value) > limits[key]:
                raise ValueError("Invalid or oversized skill draft field.")
            fields[key] = _required_text(value, key)
        if (type(evidence_ids) not in (tuple, list) or len(evidence_ids) > 16
                or any(type(i) is not str or not i.strip() or len(i) > 128 for i in evidence_ids)):
            raise ValueError("Skill evidence IDs must be bounded strings.")
        ids = sorted(set(evidence_ids))
        with self.store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            body = {"schema": "titan.evolve.skill-draft.v1", **fields,
                    "evidence": _skill_evidence(db, ids)}
            encoded = _skill_json(body)
            identity = "skill-draft:" + _skill_digest(body)
            row = db.execute("SELECT * FROM proposals WHERE proposal_id=?", (identity,)).fetchone()
            if row is not None:
                saved = db.execute("SELECT canonical_json FROM skill_drafts WHERE proposal_id=?",
                                   (identity,)).fetchone()
                if saved is None or saved[0] != encoded:
                    raise ValueError("Existing skill draft evidence has changed.")
                return ImprovementProposal(*(row[k] for k in (
                    "proposal_id", "title", "description", "rationale", "expected_benefit",
                    "risk_level", "status", "created_at"))), False
            proposal = ImprovementProposal(identity, "Proposed skill: " + fields["name"],
                fields["description"], fields["rationale"],
                "Reusable capability after testing and human approval.", "LOW", "PROPOSED", _now())
            db.execute("INSERT INTO proposals(proposal_id,title,description,rationale,expected_benefit,risk_level,status,created_at) VALUES(?,?,?,?,?,?,?,?)",
                       tuple(asdict(proposal).values()))
            db.execute("INSERT INTO skill_drafts VALUES(?,?)", (identity, encoded))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       ("SKILL_DRAFT_PROPOSED", "proposal", identity,
                        _skill_json({"evidence_count": len(ids), "research_only": True}), _now()))
            return proposal, True

    def record_experiment(self, proposal_id: str, baseline_metric: float, candidate_metric: float,
                          metric_name: str, sample_size: int, out_of_sample: bool,
                          safety_checks_passed: bool, metric_direction: str = "higher") -> ExperimentResult:
        if isinstance(proposal_id, str) and proposal_id.startswith("diagnostic-trial:"):
            raise PermissionError("Diagnostic trials cannot qualify for promotion.")
        for name, value in (("baseline_metric", baseline_metric), ("candidate_metric", candidate_metric)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"{name} must be finite.")
        if isinstance(sample_size, bool) or not isinstance(sample_size, int) or sample_size < 1:
            raise ValueError("sample_size must be a positive integer.")
        if sample_size < 30:
            raise ValueError("At least 30 observations are required before an experiment can qualify for promotion.")
        if metric_direction not in {"higher", "lower"}:
            raise ValueError("metric_direction must be higher or lower.")
        if not isinstance(out_of_sample, bool) or not isinstance(safety_checks_passed, bool):
            raise ValueError("Validation flags must be booleans.")
        metric = _required_text(metric_name, "metric_name")
        # Direction is explicit so lower-is-better metrics (e.g. drawdown) are handled correctly.
        improved = candidate_metric > baseline_metric if metric_direction == "higher" else candidate_metric < baseline_metric
        result = "PASS" if improved and out_of_sample and safety_checks_passed else "FAIL"
        exp = ExperimentResult(str(uuid.uuid4()), proposal_id, float(baseline_metric), float(candidate_metric),
                               metric, sample_size, out_of_sample, safety_checks_passed, result, _now())
        with self.store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            proposal = db.execute("SELECT status FROM proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
            if not proposal:
                raise ValueError("Unknown proposal_id.")
            if proposal["status"] == "RESEARCH_ONLY":
                raise PermissionError("Diagnostic trials cannot qualify for promotion.")
            if proposal["status"] in {"REJECTED", "PROMOTED"}:
                raise ValueError("Cannot experiment on a rejected or already promoted proposal.")
            db.execute("INSERT INTO experiments VALUES(?,?,?,?,?,?,?,?,?,?)", (exp.experiment_id, exp.proposal_id,
                exp.baseline_metric, exp.candidate_metric, exp.metric_name, exp.sample_size, int(exp.out_of_sample),
                int(exp.safety_checks_passed), exp.result, exp.recorded_at))
            db.execute("UPDATE proposals SET status=? WHERE proposal_id=?", ("VALIDATED" if result == "PASS" else "EXPERIMENT_FAILED", proposal_id))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       ("EXPERIMENT_" + result, "experiment", exp.experiment_id,
                        json.dumps(asdict(exp)), _now()))
        return exp

    def approve_and_promote_skill(self, proposal_id: str, name: str, description: str,
                                  instructions: str, approved_by: str) -> SkillVersion:
        """Promote validated skill metadata only; this method never executes code."""
        if isinstance(proposal_id, str) and proposal_id.startswith("diagnostic-trial:"):
            raise PermissionError("Diagnostic trials cannot qualify for promotion.")
        approver = _required_text(approved_by, "approved_by")
        with self.store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            proposal = db.execute("SELECT * FROM proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
            if not proposal:
                raise ValueError("Unknown proposal_id.")
            if proposal["status"] != "VALIDATED":
                raise PermissionError("Promotion requires a passing out-of-sample experiment and safety checks.")
            if proposal_id.startswith("skill-draft:"):
                draft = db.execute("SELECT canonical_json FROM skill_drafts WHERE proposal_id=?",
                                   (proposal_id,)).fetchone()
                if draft is None:
                    raise PermissionError("Skill draft receipt missing.")
                body = json.loads(draft[0])
                if ("skill-draft:" + _skill_digest(body) != proposal_id
                        or (name.strip(), description.strip(), instructions.strip()) !=
                           (body["name"], body["description"], body["instructions"])):
                    raise PermissionError("Promotion must match the original skill draft.")
                try:
                    current = _skill_evidence(db, [item["learning_id"] for item in body["evidence"]])
                except ValueError as exc:
                    raise PermissionError("Skill draft evidence is missing.") from exc
                if current != body["evidence"]:
                    raise PermissionError("Skill draft evidence has changed.")
            latest = db.execute("SELECT MAX(version) AS version FROM skills WHERE skill_id=?", (proposal_id,)).fetchone()
            version = (latest["version"] or 0) + 1
            skill = SkillVersion(proposal_id, _required_text(name, "name"), version,
                                 _required_text(description, "description"),
                                 _required_text(instructions, "instructions"), "ACTIVE", approver, _now())
            db.execute("INSERT INTO skills VALUES(?,?,?,?,?,?,?,?)", (skill.skill_id, skill.version,
                skill.name, skill.description, skill.instructions, skill.status, skill.approved_by, skill.created_at))
            db.execute("UPDATE proposals SET status='PROMOTED', approved_by=? WHERE proposal_id=?", (approver, proposal_id))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       ("SKILL_PROMOTED", "skill", skill.skill_id,
                        json.dumps({"version": version, "approved_by": approver}), _now()))
        return skill

    def rollback_skill(self, skill_id: str, target_version: int, approved_by: str) -> SkillVersion:
        """Reactivate an existing version with an explicit human operator recorded."""
        approver = _required_text(approved_by, "approved_by")
        with self.store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            target = db.execute("SELECT * FROM skills WHERE skill_id=? AND version=?", (skill_id, target_version)).fetchone()
            if not target:
                raise ValueError("Target skill version does not exist.")
            db.execute("UPDATE skills SET status='ROLLED_BACK' WHERE skill_id=? AND status='ACTIVE'", (skill_id,))
            db.execute("UPDATE skills SET status='ACTIVE', approved_by=? WHERE skill_id=? AND version=?",
                       (approver, skill_id, target_version))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       ("SKILL_ROLLBACK", "skill", skill_id,
                        json.dumps({"target_version": target_version, "approved_by": approver}), _now()))
            row = db.execute("SELECT * FROM skills WHERE skill_id=? AND version=?", (skill_id, target_version)).fetchone()
        return SkillVersion(row["skill_id"], row["name"], row["version"], row["description"],
                            row["instructions"], row["status"], row["approved_by"], row["created_at"])

    def list_active_skills(self) -> list[SkillVersion]:
        with self.store._connect() as db:
            rows = db.execute("SELECT * FROM skills WHERE status='ACTIVE' ORDER BY name, version DESC").fetchall()
        return [SkillVersion(r["skill_id"], r["name"], r["version"], r["description"],
                             r["instructions"], r["status"], r["approved_by"], r["created_at"]) for r in rows]

    def create_agent_coordinator(self):
        """Return the allow-listed TITAN EVOLVE specialist-agent coordinator.

        Imported lazily to keep the core learning engine lightweight and avoid
        a module-import cycle. Agent execution remains local and supervised.
        """
        from .agents import EvolutionAgentCoordinator
        return EvolutionAgentCoordinator(self)

    def get_status(self) -> dict[str, int]:
        with self.store._connect() as db:
            return {
                "learnings": db.execute("SELECT COUNT(*) FROM learnings").fetchone()[0],
                "proposals": db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0],
                "experiments": db.execute("SELECT COUNT(*) FROM experiments").fetchone()[0],
                "active_skills": db.execute("SELECT COUNT(*) FROM skills WHERE status='ACTIVE'").fetchone()[0],
                "pending_code_reviews": db.execute("SELECT COUNT(*) FROM code_change_proposals WHERE status='PROPOSED_FOR_REVIEW'").fetchone()[0],
                "accepted_code_proposals": db.execute("SELECT COUNT(*) FROM code_change_proposals WHERE status='ACCEPTED_FOR_MANUAL_MERGE'").fetchone()[0],
                "regime_observations": db.execute("SELECT COALESCE(SUM(observations),0) FROM strategy_regime_evidence").fetchone()[0],
            }
