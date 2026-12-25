"""Audited code-change proposals. Candidate code is parsed, stored and reviewed,
never executed or automatically applied by TITAN EVOLVE.
"""
from __future__ import annotations

import ast
import hashlib
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


_ALLOWED_PREFIX = "src/nexus_titan/research/"
_PROTECTED_PREFIXES = (
    "src/nexus_titan/risk/", "src/nexus_titan/virtual/", "src/nexus_titan/storage/",
    "src/nexus_titan/security/", "src/nexus_titan/brokers/",
)
_FORBIDDEN_IMPORTS = {
    "os", "sys", "subprocess", "socket", "ctypes", "pickle", "multiprocessing",
    "importlib", "builtins", "marshal", "pathlib", "shutil", "inspect", "tempfile",
    "glob", "io", "urllib", "http", "ftplib", "asyncio", "threading", "signal",
    "resource", "pty", "fcntl", "webbrowser", "code", "codeop", "runpy",
}
_FORBIDDEN_CALLS = {
    "eval", "exec", "compile", "__import__", "open", "getattr", "setattr",
    "delattr", "globals", "locals", "vars", "input", "breakpoint", "memoryview",
}
_FORBIDDEN_ATTR_CALLS = {
    "eval", "exec", "compile", "__import__", "open", "write_text", "write_bytes",
    "read_text", "read_bytes", "unlink", "rmdir", "rmtree", "mkdir", "makedirs",
    "rename", "replace", "chmod", "chown", "system", "popen", "spawn", "getattr",
    "setattr", "delattr", "load", "loads", "dump", "dumps",
}


@dataclass(frozen=True)
class CodeChangeProposal:
    change_id: str
    relative_path: str
    rationale: str
    base_sha256: str
    candidate_sha256: str
    candidate_source: str
    status: str
    created_at: str
    reviewed_by: str | None = None


class CodeChangeProposalManager:
    """Creates reviewable source proposals in the research area only."""

    def __init__(self, db_path: str | Path = "data/titan_learning.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS audit_log (
                audit_id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL,
                entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, details_json TEXT NOT NULL,
                created_at TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS code_change_proposals (
                change_id TEXT PRIMARY KEY, relative_path TEXT NOT NULL, rationale TEXT NOT NULL,
                base_sha256 TEXT NOT NULL, candidate_sha256 TEXT NOT NULL, candidate_source TEXT NOT NULL,
                status TEXT NOT NULL, created_at TEXT NOT NULL, reviewed_by TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS code_evolution_lineage (
                change_id TEXT PRIMARY KEY REFERENCES code_change_proposals(change_id),
                parent_id TEXT REFERENCES code_change_proposals(change_id),
                depth INTEGER NOT NULL CHECK(depth BETWEEN 1 AND 4),
                manifest_json TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS code_evolution_benchmarks (
                change_id TEXT PRIMARY KEY REFERENCES code_evolution_lineage(change_id),
                report_json TEXT NOT NULL, report_sha256 TEXT NOT NULL)""")

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _validate_source(source: str) -> None:
        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            raise ValueError(f"Candidate source has a syntax error: {exc.msg}") from exc
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = (
                    [alias.name.split(".")[0] for alias in node.names]
                    if isinstance(node, ast.Import)
                    else [(node.module or "").split(".")[0]]
                )
                if _FORBIDDEN_IMPORTS.intersection(names):
                    raise PermissionError("Candidate imports a prohibited process/network/filesystem/native module.")
            if isinstance(node, ast.Attribute):
                if node.attr.startswith("__") and node.attr.endswith("__"):
                    raise PermissionError(f"Candidate accesses prohibited dunder attribute: {node.attr}")
            if isinstance(node, ast.Name):
                if node.id in {"__builtins__", "__loader__", "__spec__", "__import__"}:
                    raise PermissionError(f"Candidate references prohibited dunder identifier: {node.id}")
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_CALLS:
                    raise PermissionError(f"Candidate uses prohibited dynamic execution or reflection: {node.func.id}")
                if isinstance(node.func, ast.Attribute) and node.func.attr in _FORBIDDEN_ATTR_CALLS:
                    raise PermissionError(f"Candidate calls prohibited method or attribute: {node.func.attr}")

    def propose(self, project_root: str | Path, relative_path: str, candidate_source: str,
                rationale: str) -> CodeChangeProposal:
        root = Path(project_root).resolve()
        rel = Path(relative_path).as_posix()
        if not rel.startswith(_ALLOWED_PREFIX) or rel.startswith(_PROTECTED_PREFIXES):
            raise PermissionError("Self-coding proposals are restricted to src/nexus_titan/research/.")
        target = (root / rel).resolve()
        research_root = (root / "src/nexus_titan/research").resolve()
        if research_root not in target.parents or not target.is_file():
            raise PermissionError("Resolved target must remain inside src/nexus_titan/research/.")
        if (type(rationale) is not str or type(candidate_source) is not str
                or not rationale.strip() or not candidate_source.strip()
                or len(rationale) > 10000 or len(candidate_source) > 200000):
            raise ValueError("rationale and candidate_source are required.")
        self._validate_source(candidate_source)
        base = target.read_bytes()
        candidate = candidate_source.encode("utf-8")
        item = CodeChangeProposal(str(uuid.uuid4()), rel, rationale.strip(),
            hashlib.sha256(base).hexdigest(), hashlib.sha256(candidate).hexdigest(),
            candidate_source, "PROPOSED_FOR_REVIEW", datetime.now(timezone.utc).isoformat())
        with self._connect() as db:
            db.execute("INSERT INTO code_change_proposals VALUES(?,?,?,?,?,?,?,?,?)", (
                item.change_id, item.relative_path, item.rationale, item.base_sha256,
                item.candidate_sha256, item.candidate_source, item.status, item.created_at, None))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                ("CODE_CHANGE_PROPOSED", "code_change", item.change_id,
                 json.dumps({"path": rel, "base_sha256": item.base_sha256, "candidate_sha256": item.candidate_sha256}, sort_keys=True), item.created_at))
        return item

    @staticmethod
    def _canonical(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)

    @staticmethod
    def _digest(value):
        return hashlib.sha256(CodeChangeProposalManager._canonical(value).encode("utf-8")).hexdigest()

    @staticmethod
    def _public_shape(source):
        """Descriptive top-level class/function compatibility, not full API proof."""
        shape = {}
        for node in ast.parse(source).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and not node.name.startswith("_"):
                shape[node.name] = (type(node).__name__, ast.dump(node.args, include_attributes=False)
                                    if not isinstance(node, ast.ClassDef) else None)
        return shape

    def _lineage(self, db, change_id):
        row = db.execute("SELECT * FROM code_change_proposals WHERE change_id=?", (change_id,)).fetchone()
        lineage = db.execute("SELECT parent_id,depth,manifest_json FROM code_evolution_lineage WHERE change_id=?",
                             (change_id,)).fetchone()
        if row is None or lineage is None:
            raise ValueError("Unknown evolution candidate")
        manifest = json.loads(lineage[2])
        if (change_id != "evo-code:" + self._digest([row[1], row[3], row[4]])
                or hashlib.sha256(row[5].encode("utf-8")).hexdigest() != row[4]
                or manifest.get("change_id") != change_id or manifest.get("parent_id") != lineage[0]
                or manifest.get("depth") != lineage[1]
                or manifest.get("relative_path") != row[1] or manifest.get("base_sha256") != row[3]
                or manifest.get("candidate_sha256") != row[4]):
            raise ValueError("Evolution lineage integrity mismatch")
        return CodeChangeProposal(*row), manifest

    def propose_evolution(self, project_root, relative_path, candidate_source, rationale, *, parent_id=None):
        """Atomic content-addressed candidate archive; rejected parents only.

        New variants remain research-only. No generated source is executed.
        """
        root = Path(project_root).resolve()
        rel = Path(relative_path).as_posix()
        research = (root / _ALLOWED_PREFIX).resolve()
        target = (root / rel).resolve()
        if (not rel.startswith(_ALLOWED_PREFIX) or research not in target.parents
                or not target.is_file() or target.suffix != ".py"
                or target.relative_to(root).as_posix() != rel):
            raise PermissionError("Evolution target must be a canonical research Python file")
        if (type(candidate_source) is not str or not candidate_source.strip() or len(candidate_source) > 200000
                or type(rationale) is not str or not rationale.strip() or len(rationale) > 10000
                or (parent_id is not None and (type(parent_id) is not str or
                    re.fullmatch(r"evo-code:[a-f0-9]{64}", parent_id) is None))):
            raise ValueError("Invalid evolution proposal fields")
        self._validate_source(candidate_source)
        base = target.read_bytes()
        if len(base) > 400000:
            raise ValueError("Base source exceeds research budget")
        base_sha = hashlib.sha256(base).hexdigest()
        candidate_sha = hashlib.sha256(candidate_source.encode("utf-8")).hexdigest()
        if base_sha == candidate_sha:
            raise ValueError("Evolution candidate must differ from baseline")
        before, after = self._public_shape(base.decode("utf-8")), self._public_shape(candidate_source)
        regressions = sorted(k for k in before if before[k] != after.get(k))
        identity = "evo-code:" + self._digest([rel, base_sha, candidate_sha])
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT 1 FROM code_change_proposals WHERE change_id=?", (identity,)).fetchone()
            if existing:
                item, manifest = self._lineage(db, identity)
                if manifest["parent_id"] != parent_id:
                    raise ValueError("Candidate already archived under different lineage")
                return item, manifest, False
            depth = 1
            if parent_id is not None:
                parent, parent_manifest = self._lineage(db, parent_id)
                if (parent.status != "REJECTED" or parent.relative_path != rel
                        or parent.base_sha256 != base_sha):
                    raise PermissionError("Revision requires a rejected parent on the same frozen baseline")
                depth = parent_manifest["depth"] + 1
                if depth > 4:
                    raise ValueError("Evolution lineage depth exceeds budget")
            manifest = {"schema": "titan.code-evolution-lineage.v1", "change_id": identity,
                        "parent_id": parent_id, "depth": depth, "relative_path": rel,
                        "base_sha256": base_sha, "candidate_sha256": candidate_sha,
                        "top_level_api_regressions": regressions, "source_executed": False,
                        "manual_merge_authorized": False}
            stamp = datetime.now(timezone.utc).isoformat()
            item = CodeChangeProposal(identity, rel, rationale.strip(), base_sha, candidate_sha,
                                      candidate_source, "PROPOSED_FOR_REVIEW", stamp)
            db.execute("INSERT INTO code_change_proposals VALUES(?,?,?,?,?,?,?,?,?)",
                       (item.change_id, item.relative_path, item.rationale, item.base_sha256,
                        item.candidate_sha256, item.candidate_source, item.status, stamp, None))
            db.execute("INSERT INTO code_evolution_lineage VALUES(?,?,?,?)",
                       (identity, parent_id, depth, self._canonical(manifest)))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       ("CODE_EVOLUTION_PROPOSED", "code_change", identity, self._canonical(manifest), stamp))
            return item, manifest, True

    def record_evolution_benchmark(self, project_root, change_id, *, suite_sha256,
                                   base_sha256, candidate_sha256, baseline_artifact_sha256,
                                   candidate_artifact_sha256, baseline_cases, candidate_cases):
        """Compare externally declared paired test outcomes, never execute code.

        Digests identify artifacts but do not authenticate a runner or test suite.
        The immutable receipt is a research hint, not merge authorization.
        """
        hashes = (suite_sha256, base_sha256, candidate_sha256,
                  baseline_artifact_sha256, candidate_artifact_sha256)
        if any(type(v) is not str or re.fullmatch(r"[a-f0-9]{64}", v) is None for v in hashes):
            raise ValueError("Benchmark requires canonical SHA-256 pins")
        for cases in (baseline_cases, candidate_cases):
            if (type(cases) is not dict or not 3 <= len(cases) <= 256
                    or any(type(k) is not str or re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", k) is None
                           or type(v) is not bool for k, v in cases.items())):
                raise ValueError("Benchmark cases must contain bounded IDs and strict booleans")
        if set(baseline_cases) != set(candidate_cases):
            raise ValueError("Benchmark requires identical paired case IDs")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            item, manifest = self._lineage(db, change_id)
            if (base_sha256 != item.base_sha256 or candidate_sha256 != item.candidate_sha256
                    or not self.is_base_unchanged(project_root, change_id)):
                raise ValueError("Benchmark source baseline or candidate digest mismatch")
            regressions = sorted(k for k in baseline_cases if baseline_cases[k] and not candidate_cases[k])
            fixes = sorted(k for k in baseline_cases if not baseline_cases[k] and candidate_cases[k])
            failures = sorted(k for k, passed in candidate_cases.items() if not passed)
            blockers = []
            if regressions:
                blockers.append("TEST_REGRESSION")
            if failures:
                blockers.append("UNRESOLVED_FAILURE")
            if not fixes:
                blockers.append("NO_OBSERVED_FIX")
            if manifest["top_level_api_regressions"]:
                blockers.append("STATIC_API_REGRESSION")
            report = {"schema": "titan.code-evolution-benchmark.v1", "change_id": change_id,
                      "suite_sha256": suite_sha256, "base_sha256": base_sha256,
                      "candidate_sha256": candidate_sha256, "baseline_artifact_sha256": baseline_artifact_sha256,
                      "candidate_artifact_sha256": candidate_artifact_sha256,
                      "baseline_cases": dict(baseline_cases), "candidate_cases": dict(candidate_cases),
                      "fixed_cases": fixes, "regressed_cases": regressions, "failed_cases": failures,
                      "blockers": blockers,
                      "disposition": "REVISE_OR_REJECT" if blockers else "FURTHER_REVIEW_ONLY",
                      "independent_runner_verified": False, "source_executed": False,
                      "manual_merge_authorized": False, "live_trading_authorized": False}
            encoded, digest = self._canonical(report), self._digest(report)
            prior = db.execute("SELECT report_json,report_sha256 FROM code_evolution_benchmarks WHERE change_id=?",
                               (change_id,)).fetchone()
            if prior is not None:
                if prior != (encoded, digest):
                    raise ValueError("Existing benchmark receipt cannot be rewritten")
                return {**report, "report_sha256": digest, "added": False}
            if item.status != "PROPOSED_FOR_REVIEW":
                raise PermissionError("Only unreviewed evolution candidates can register evidence")
            db.execute("INSERT INTO code_evolution_benchmarks VALUES(?,?,?)", (change_id, encoded, digest))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                       ("CODE_EVOLUTION_BENCHMARK", "code_change", change_id,
                        self._canonical({"report_sha256": digest, "blockers": blockers}),
                        datetime.now(timezone.utc).isoformat()))
            return {**report, "report_sha256": digest, "added": True}

    def evolution_feedback(self, change_id):
        """Return bounded structured failure history for a later research revision."""
        with self._connect() as db:
            item, manifest = self._lineage(db, change_id)
            row = db.execute("SELECT report_json,report_sha256 FROM code_evolution_benchmarks WHERE change_id=?",
                             (change_id,)).fetchone()
        report = None
        if row is not None:
            report = json.loads(row[0])
            if (self._digest(report) != row[1] or report.get("change_id") != change_id
                    or report.get("base_sha256") != item.base_sha256
                    or report.get("candidate_sha256") != item.candidate_sha256):
                raise ValueError("Benchmark feedback integrity mismatch")
        return {"lineage": manifest, "status": item.status, "benchmark": report,
                "independent_runner_verified": False, "manual_merge_authorized": False}

    def is_base_unchanged(self, project_root: str | Path, change_id: str) -> bool:
        """Check whether the source file still matches the proposal's recorded base hash."""
        with self._connect() as db:
            row = db.execute("SELECT relative_path, base_sha256 FROM code_change_proposals WHERE change_id=?",
                             (change_id,)).fetchone()
        if not row:
            raise ValueError("Unknown code change proposal.")
        root = Path(project_root).resolve()
        target = (root / row[0]).resolve()
        research_root = (root / "src/nexus_titan/research").resolve()
        if research_root not in target.parents or not target.is_file():
            return False
        current_hash = hashlib.sha256(target.read_bytes()).hexdigest()
        return current_hash == row[1]

    def mark_reviewed(self, change_id: str, reviewed_by: str, accepted: bool) -> CodeChangeProposal:
        if type(reviewed_by) is not str or not reviewed_by.strip() or len(reviewed_by) > 1000 or type(accepted) is not bool:
            raise ValueError("A reviewer and explicit boolean decision are required.")
        status = "ACCEPTED_FOR_MANUAL_MERGE" if accepted else "REJECTED"
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM code_change_proposals WHERE change_id=?", (change_id,)).fetchone()
            if not row:
                raise ValueError("Unknown code change proposal.")
            if row[6] != "PROPOSED_FOR_REVIEW":
                raise ValueError("Only unreviewed code proposals can be reviewed.")
            if accepted:
                if change_id.startswith("evo-code:") or db.execute(
                        "SELECT 1 FROM code_evolution_lineage WHERE change_id=?", (change_id,)).fetchone():
                    raise PermissionError("Evolution archive is research-only; independent external review is required")
                if (type(row[5]) is not str or len(row[5]) > 200000
                        or hashlib.sha256(row[5].encode("utf-8")).hexdigest() != row[4]):
                    raise ValueError("Stored candidate source does not match its recorded digest.")
                self._validate_source(row[5])
            db.execute("UPDATE code_change_proposals SET status=?, reviewed_by=? WHERE change_id=?",
                       (status, reviewed_by.strip(), change_id))
            db.execute("INSERT INTO audit_log(event,entity_type,entity_id,details_json,created_at) VALUES(?,?,?,?,?)",
                ("CODE_CHANGE_REVIEWED", "code_change", change_id,
                 json.dumps({"status": status, "reviewed_by": reviewed_by.strip()}), datetime.now(timezone.utc).isoformat()))
            updated = db.execute("SELECT * FROM code_change_proposals WHERE change_id=?", (change_id,)).fetchone()
        return CodeChangeProposal(*updated)
