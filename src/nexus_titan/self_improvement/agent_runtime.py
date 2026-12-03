"""Controlled runtime and collaboration layer for human-approved TITAN agents.

Only declarative specifications present in the permanent ACE registry can run.
Agents can invoke only pre-registered, allowlisted Python adapters. Generated code
is never imported or executed. Tasks are persisted, idempotent, auditable and
coordinated through explicit dependencies and an append-only message inbox.
"""
from __future__ import annotations

import json
import hashlib
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .agent_creation import AgentCreationEngine, _ALLOWED_TOOLS, _PROTECTED_CAPABILITIES


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _strict_json(raw: str) -> Any:
    def pairs(items):
        result={}
        for k,v in items:
            if k in result:
                raise ValueError("Duplicate JSON key")
            result[k]=v
        return result
    def constant(_):
        raise ValueError("Nonfinite JSON constant")
    try:
        if type(raw) is not str or len(raw.encode("utf-8"))>1_000_000:
            raise ValueError("Invalid JSON byte budget")
        parsed=json.loads(raw,object_pairs_hook=pairs,parse_constant=constant)
        # Also rejects overflowed numeric literals such as 1e999.
        _json(parsed)
        return parsed
    except (ValueError,TypeError,UnicodeError,RecursionError,OverflowError) as exc:
        raise AgentRuntimeError("Invalid or oversized runtime JSON payload.") from exc


def _json_safe(value: Any) -> Any:
    """Round-trip bounded JSON data; reject invalid and oversized payloads."""
    try:
        return _strict_json(_json(value))
    except (ValueError,TypeError,UnicodeError,RecursionError,OverflowError) as exc:
        raise AgentRuntimeError("Invalid or oversized task/tool JSON payload.") from exc


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    handler: Callable[[Mapping[str, Any], "ToolExecutionContext"], Any]
    retry_safe: bool = False
    max_attempts: int = 1


@dataclass(frozen=True)
class ToolExecutionContext:
    task_id: str
    agent_id: str
    inputs: Mapping[str, Any]
    dependency_outputs: Mapping[str, Any]
    prior_tool_outputs: Mapping[str, Any]


@dataclass(frozen=True)
class RuntimeTaskResult:
    task_id: str
    agent_id: str
    status: str
    output: Mapping[str, Any]
    error: str | None
    attempts: int
    duration_ms: float
    created_at: str
    updated_at: str


class AgentRuntimeError(RuntimeError):
    """Raised for rejected or invalid runtime operations."""


class AgentRuntime:
    """Run approved ACE agents through trusted tool adapters only."""

    def __init__(self, db_path: str | Path = "data/titan_learning.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._tools: dict[str, RegisteredTool] = {}
        self._lock = threading.RLock()
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runtime_tasks (
                    task_id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE,
                    workflow_id TEXT, agent_id TEXT NOT NULL,
                    input_json TEXT NOT NULL, calls_json TEXT NOT NULL,
                    status TEXT NOT NULL, output_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                    duration_ms REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runtime_agent_status
                    ON runtime_tasks(agent_id,status);
                CREATE TABLE IF NOT EXISTS runtime_task_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL, event TEXT NOT NULL,
                    details_json TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS agent_messages (
                    message_id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL,
                    from_agent TEXT NOT NULL, to_agent TEXT NOT NULL,
                    task_id TEXT NOT NULL, payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL, consumed_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_agent_messages_inbox
                    ON agent_messages(to_agent,consumed_at,created_at);
                CREATE TABLE IF NOT EXISTS runtime_workflow_plans (
                    workflow_id TEXT PRIMARY KEY, plan_sha256 TEXT NOT NULL
                );
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=15000")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def register_tool(self, name: str,
                      handler: Callable[[Mapping[str, Any], ToolExecutionContext], Any],
                      *, retry_safe: bool = False, max_attempts: int = 1) -> None:
        """Register a trusted adapter. This registers host code, not agent code."""
        if type(name) is not str or name not in _ALLOWED_TOOLS or name in _PROTECTED_CAPABILITIES:
            raise AgentRuntimeError(f"Tool is not in the runtime allowlist: {name}")
        if not callable(handler):
            raise AgentRuntimeError("Tool handler must be callable.")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not 1 <= max_attempts <= 3:
            raise AgentRuntimeError("max_attempts must be an integer from 1 to 3.")
        if type(retry_safe) is not bool:
            raise AgentRuntimeError("retry_safe must be an explicit boolean.")
        with self._lock:
            self._tools[name] = RegisteredTool(name, handler, retry_safe, max_attempts)

    def _approved_spec(self, agent_id: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute(
                """SELECT r.specification_json, r.version, r.approved_by,
                          c.specification_json AS reviewed_specification, c.status AS reviewed_status,
                          c.reviewed_by, c.agent_id AS reviewed_agent_id
                   FROM permanent_agent_registry r
                   LEFT JOIN agent_creation_records c ON c.creation_id=r.creation_id
                   WHERE r.agent_id=?""",
                (agent_id,)).fetchone()
        if row is None:
            raise AgentRuntimeError("Agent is not present in the human-approved permanent registry.")
        if (row["reviewed_status"] != "APPROVED_REGISTERED" or row["reviewed_agent_id"] != agent_id
                or type(row["approved_by"]) is not str or not row["approved_by"].strip()
                or row["approved_by"] != row["reviewed_by"]
                or row["specification_json"] != row["reviewed_specification"]
                or type(row["version"]) is not int):
            raise AgentRuntimeError("Approved registry and local review record do not match.")
        try:
            spec = _strict_json(row["specification_json"])
        except AgentRuntimeError as exc:
            raise AgentRuntimeError("Approved agent specification is invalid.") from exc
        if not isinstance(spec, dict) or spec.get("agent_id") != agent_id:
            raise AgentRuntimeError("Approved agent registry entry failed integrity validation.")
        try:
            normalized = AgentCreationEngine._normalize(spec)
        except (ValueError, PermissionError, TypeError) as exc:
            raise AgentRuntimeError("Approved specification failed schema or permission checks.") from exc
        if normalized.agent_id != agent_id or normalized.version != row["version"]:
            raise AgentRuntimeError("Approved specification identity mismatch.")
        return spec

    def submit_task(self, agent_id: str, inputs: Mapping[str, Any],
                    tool_calls: Sequence[Mapping[str, Any]], *,
                    idempotency_key: str | None = None,
                    workflow_id: str | None = None) -> str:
        """Persist a task. No tool is invoked until run_task is explicitly called."""
        if not isinstance(inputs, Mapping):
            raise AgentRuntimeError("Task inputs must be a mapping.")
        if not isinstance(tool_calls, (list, tuple)) or not tool_calls:
            raise AgentRuntimeError("At least one tool call is required.")
        if len(tool_calls) > 20:
            raise AgentRuntimeError("A task may contain at most 20 tool calls.")
        normalized_inputs = _json_safe(dict(inputs))
        spec = self._approved_spec(agent_id)
        calls: list[dict[str, Any]] = []
        permitted = set(spec.get("tools", []))
        for call in tool_calls:
            if not isinstance(call, Mapping) or set(call) - {"tool", "args"}:
                raise AgentRuntimeError("Each tool call must contain only 'tool' and 'args'.")
            tool = call.get("tool")
            args = call.get("args", {})
            if not isinstance(tool, str) or tool not in permitted:
                raise AgentRuntimeError(f"Agent did not receive permission for tool: {tool}")
            if tool not in self._tools:
                raise AgentRuntimeError(f"No trusted runtime adapter is registered for tool: {tool}")
            if not isinstance(args, Mapping):
                raise AgentRuntimeError("Tool arguments must be a mapping.")
            calls.append({"tool": tool, "args": _json_safe(dict(args))})
        if idempotency_key is not None:
            if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
                raise AgentRuntimeError("idempotency_key must be a non-empty string up to 200 characters.")
        if workflow_id is not None and (type(workflow_id) is not str
                or not workflow_id.strip() or len(workflow_id) > 200):
            raise AgentRuntimeError("workflow_id must be a bounded non-empty string.")
        _json_safe(calls)
        task_id = str(uuid.uuid4())
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if idempotency_key:
                existing = db.execute("SELECT task_id,agent_id,input_json,calls_json,workflow_id FROM runtime_tasks WHERE idempotency_key=?",
                                       (idempotency_key,)).fetchone()
                if existing:
                    if (existing["agent_id"] != agent_id or existing["workflow_id"] != workflow_id
                            or existing["input_json"] != _json(normalized_inputs)
                            or existing["calls_json"] != _json(calls)):
                        raise AgentRuntimeError("Idempotency key conflicts with existing task payload.")
                    return str(existing["task_id"])
            db.execute("""INSERT INTO runtime_tasks
                (task_id,idempotency_key,workflow_id,agent_id,input_json,calls_json,status,
                 output_json,error,attempts,duration_ms,created_at,updated_at)
                VALUES(?,?,?,?,?,?,'PENDING','{}',NULL,0,0,?,?)""",
                (task_id, idempotency_key, workflow_id, agent_id, _json(normalized_inputs),
                 _json(calls), now, now))
            self._event(db, task_id, "TASK_SUBMITTED", {"agent_id": agent_id, "call_count": len(calls)})
        return task_id

    @staticmethod
    def _event(db: sqlite3.Connection, task_id: str, event: str, details: Mapping[str, Any]) -> None:
        db.execute("INSERT INTO runtime_task_events(task_id,event,details_json,created_at) VALUES(?,?,?,?)",
                   (task_id, event, _json(dict(details)), _now()))

    def _require_running(self,task_id):
        with self._connect() as db:
            row=db.execute("SELECT status FROM runtime_tasks WHERE task_id=?",(task_id,)).fetchone()
        if row is None or row["status"]!="RUNNING":
            raise AgentRuntimeError("Task no longer running; adapter invocation blocked.")

    def run_task(self, task_id: str,
                 dependency_outputs: Mapping[str, Any] | None = None) -> RuntimeTaskResult:
        """Run one task. Completed idempotent tasks are returned without re-execution."""
        with self._lock:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT * FROM runtime_tasks WHERE task_id=?", (task_id,)).fetchone()
                if row is None:
                    raise AgentRuntimeError("Unknown runtime task.")
                if row["status"] == "COMPLETED":
                    return self._to_result(row)
                if row["status"] in {"FAILED", "BLOCKED"}:
                    return self._to_result(row)
                if row["status"] == "RUNNING":
                    raise AgentRuntimeError("Task is already running; duplicate execution is blocked.")
                if row["status"] != "PENDING":
                    raise AgentRuntimeError("Unknown task state; execution blocked.")
                agent_id = row["agent_id"]
                input_json = row["input_json"]
                calls_json = row["calls_json"]
                db.execute("UPDATE runtime_tasks SET status='RUNNING',updated_at=? WHERE task_id=?",
                           (_now(), task_id))
                self._event(db, task_id, "TASK_STARTED", {"agent_id": agent_id})
            started = time.perf_counter()
            prior_outputs: dict[str, Any] = {}
            total_attempts = 0
            try:
                # Decode inside the terminal-failure handler, after claiming
                # the task. Invalid stored JSON cannot remain indefinitely queued.
                inputs = _strict_json(input_json)
                calls = _strict_json(calls_json)
                # Re-check approval at execution time; revocation blocks queued tasks.
                spec = self._approved_spec(agent_id)
                permitted = set(spec.get("tools", []))
                if (type(inputs) is not dict or type(calls) is not list or not 1 <= len(calls) <= 20
                        or any(type(call) is not dict or set(call) != {"tool", "args"}
                               or type(call["tool"]) is not str or type(call["args"]) is not dict
                               or call["tool"] not in permitted or call["tool"] not in self._tools
                               for call in calls)):
                    raise AgentRuntimeError("Persisted task shape or permissions invalid.")
                inputs = _json_safe(inputs)
                calls = _json_safe(calls)
                dependencies = _json_safe(dict(dependency_outputs or {}))
                for index, call in enumerate(calls):
                    tool_def = self._tools.get(call["tool"])
                    if tool_def is None or call["tool"] not in permitted:
                        raise AgentRuntimeError("Runtime tool permission changed after task submission.")
                    attempts = 0
                    while True:
                        if call["tool"] not in set(self._approved_spec(agent_id).get("tools", [])):
                            raise AgentRuntimeError("Runtime approval changed before adapter invocation.")
                        self._require_running(task_id)
                        context = ToolExecutionContext(task_id, agent_id, _json_safe(inputs),
                                                       _json_safe(dependencies), _json_safe(prior_outputs))
                        attempts += 1
                        total_attempts += 1
                        try:
                            result = tool_def.handler(_json_safe(call["args"]), context)
                            break
                        except Exception:
                            if not tool_def.retry_safe or attempts >= tool_def.max_attempts:
                                raise
                            time.sleep(min(0.05 * (2 ** (attempts - 1)), 0.2))
                    # A returned result or an aggregate serialization failure is
                    # not a reason to invoke a completed callback again.
                    self._require_running(task_id)
                    checked = _json_safe(result)
                    prior_outputs[f"{index}:{call['tool']}"] = checked
                    _json_safe(prior_outputs)
                output = {"tool_outputs": prior_outputs,
                          "dependency_outputs_received": sorted((dependency_outputs or {}).keys()),
                          "agent_id": agent_id}
                duration = round((time.perf_counter() - started) * 1000, 3)
                self._finish(task_id, "COMPLETED", _json_safe(output), None, total_attempts, duration)
            except Exception as exc:
                duration = round((time.perf_counter() - started) * 1000, 3)
                # Adapter errors can contain private inputs/credentials.
                error = f"{type(exc).__name__}: Runtime task failed; review local adapter configuration."
                try:
                    self._finish(task_id, "FAILED", {}, error, total_attempts, duration)
                except AgentRuntimeError:
                    # Recovery may already have committed a terminal failure.
                    # Never overwrite it or resurrect the task.
                    terminal=self.get_task(task_id)
                    if terminal.status not in ("FAILED","BLOCKED"):
                        raise
                    return terminal
            return self.get_task(task_id)

    def _finish(self, task_id: str, status: str, output: Mapping[str, Any],
                error: str | None, attempts: int, duration: float) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute("""UPDATE runtime_tasks SET status=?,output_json=?,error=?,attempts=?,
                duration_ms=?,updated_at=? WHERE task_id=? AND status='RUNNING'""",
                (status, _json(dict(output)), error, attempts, duration, _now(), task_id))
            if updated.rowcount != 1:
                raise AgentRuntimeError("Task is no longer running; terminal state preserved.")
            self._event(db, task_id, "TASK_" + status,
                        {"attempts": attempts, "duration_ms": duration, "error": error})

    @staticmethod
    def _to_result(row: sqlite3.Row) -> RuntimeTaskResult:
        return RuntimeTaskResult(row["task_id"], row["agent_id"], row["status"],
                                 _strict_json(row["output_json"]), row["error"],
                                 int(row["attempts"]), float(row["duration_ms"]),
                                 row["created_at"], row["updated_at"])

    def get_task(self, task_id: str) -> RuntimeTaskResult:
        with self._connect() as db:
            row = db.execute("SELECT * FROM runtime_tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise AgentRuntimeError("Unknown runtime task.")
        return self._to_result(row)

    def pending_task_ids(self, *, limit: int = 20) -> list[str]:
        """List durable PENDING tasks in FIFO order for a local worker loop."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise AgentRuntimeError("Pending-task limit must be between 1 and 100.")
        with self._connect() as db:
            rows = db.execute("SELECT task_id FROM runtime_tasks WHERE status='PENDING' "
                              "ORDER BY created_at,task_id LIMIT ?", (limit,)).fetchall()
        return [str(row["task_id"]) for row in rows]

    def run_pending(self, *, limit: int = 10) -> list[RuntimeTaskResult]:
        """Execute a bounded batch of queued tasks; crashed RUNNING tasks are not replayed."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise AgentRuntimeError("Worker batch limit must be between 1 and 50.")
        return [self.run_task(task_id) for task_id in self.pending_task_ids(limit=limit)]

    def metrics(self) -> dict[str, Any]:
        """Return measured task success/failure and latency per approved agent."""
        with self._connect() as db:
            rows = db.execute("""SELECT agent_id,COUNT(*) AS total,
                SUM(CASE WHEN status='COMPLETED' THEN 1 ELSE 0 END) AS completed,
                SUM(CASE WHEN status='FAILED' THEN 1 ELSE 0 END) AS failed,
                AVG(CASE WHEN status IN ('COMPLETED','FAILED') THEN duration_ms END) AS avg_ms,
                SUM(attempts) AS attempts FROM runtime_tasks GROUP BY agent_id ORDER BY agent_id""").fetchall()
        agents = {}
        for row in rows:
            total, completed, failed = int(row["total"]), int(row["completed"] or 0), int(row["failed"] or 0)
            agents[row["agent_id"]] = {
                "total_tasks": total, "completed": completed, "failed": failed,
                "success_rate_pct": round(completed / (completed + failed) * 100, 2) if completed + failed else None,
                "average_duration_ms": round(float(row["avg_ms"] or 0), 3),
                "tool_attempts": int(row["attempts"] or 0),
            }
        return {"agents": agents, "overall": {
            "total_tasks": sum(v["total_tasks"] for v in agents.values()),
            "completed": sum(v["completed"] for v in agents.values()),
            "failed": sum(v["failed"] for v in agents.values()),
        }}

    def inbox(self, agent_id: str, *, limit: int = 100, consume: bool = False) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise AgentRuntimeError("Inbox limit must be between 1 and 500.")
        if type(consume) is not bool:
            raise AgentRuntimeError("Inbox consumption requires an explicit boolean.")
        with self._connect() as db:
            if consume:
                db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT * FROM agent_messages WHERE to_agent=? AND consumed_at IS NULL
                ORDER BY created_at,message_id LIMIT ?""", (agent_id, limit)).fetchall()
            messages = [{"message_id": r["message_id"], "workflow_id": r["workflow_id"],
                         "from_agent": r["from_agent"], "to_agent": r["to_agent"],
                         "task_id": r["task_id"], "payload": _strict_json(r["payload_json"]),
                         "created_at": r["created_at"]} for r in rows]
            if consume and messages:
                db.executemany("UPDATE agent_messages SET consumed_at=? WHERE message_id=?",
                               [(_now(), m["message_id"]) for m in messages])
        return messages

    def task_events(self, task_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT event,details_json,created_at FROM runtime_task_events "
                              "WHERE task_id=? ORDER BY event_id", (task_id,)).fetchall()
        return [{"event": r["event"], "details": _strict_json(r["details_json"]),
                 "created_at": r["created_at"]} for r in rows]

    def recover_interrupted_tasks(self) -> int:
        """Fail stale RUNNING tasks closed; never replay possibly non-idempotent calls."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT task_id FROM runtime_tasks WHERE status='RUNNING'").fetchall()
            for row in rows:
                db.execute("UPDATE runtime_tasks SET status='FAILED',error=?,updated_at=? WHERE task_id=?",
                           ("AgentRuntimeError: Interrupted task not auto-replayed; manual review required.",
                            _now(), row["task_id"]))
                self._event(db, row["task_id"], "TASK_INTERRUPTED_FAIL_CLOSED", {})
        return len(rows)


class AgentWorkflowCoordinator:
    """Execute a dependency graph and pass verified outputs to downstream agents."""

    def __init__(self, runtime: AgentRuntime) -> None:
        self.runtime = runtime

    @staticmethod
    def _topological_order(tasks: Sequence[Mapping[str, Any]]) -> list[str]:
        if not isinstance(tasks,(list,tuple)) or not 1<=len(tasks)<=100 or any(
                not isinstance(t,Mapping) for t in tasks):
            raise AgentRuntimeError("Bounded workflow task list required.")
        ids = [task.get("task_id") for task in tasks]
        if any(type(item) is not str or not 1<=len(item)<=100
               or not item.isprintable() or item.strip()!=item for item in ids) or len(set(ids)) != len(ids):
            raise AgentRuntimeError("Workflow must have unique, non-empty task_id values.")
        known = set(ids)
        for task in tasks:
            dep=task.get("depends_on",[])
            if (not isinstance(dep,(list,tuple)) or len(dep)>100
                    or any(type(d) is not str for d in dep) or len(set(dep))!=len(dep)):
                raise AgentRuntimeError("depends_on must contain unique task IDs.")
        deps = {str(t["task_id"]): set(t.get("depends_on", [])) for t in tasks}
        if any(dep not in known for values in deps.values() for dep in values):
            raise AgentRuntimeError("Workflow references an unknown dependency.")
        ordered: list[str] = []
        pending = {key: set(value) for key, value in deps.items()}
        while pending:
            ready = sorted(key for key, value in pending.items() if not value)
            if not ready:
                raise AgentRuntimeError("Workflow contains a dependency cycle.")
            for key in ready:
                ordered.append(key)
                pending.pop(key)
            for value in pending.values():
                value.difference_update(ready)
        return ordered

    def execute_workflow(self, tasks: Sequence[Mapping[str, Any]], *,
                         workflow_id: str | None = None) -> dict[str, Any]:
        order = self._topological_order(tasks)
        if workflow_id is None:
            workflow_id = str(uuid.uuid4())
        if type(workflow_id) is not str or not workflow_id.isprintable() or not workflow_id.strip() or len(workflow_id) > 200:
            raise AgentRuntimeError("workflow_id must be a non-empty string up to 200 characters.")
        # Validate every node before invoking the first adapter. Approval is
        # also rechecked at actual submission/execution time.
        tasks=_json_safe(list(tasks))
        for task in tasks:
            if (set(task)-{"task_id","agent_id","inputs","tool_calls","depends_on"}
                    or type(task.get("agent_id")) is not str
                    or type(task.get("inputs",{})) is not dict
                    or type(task.get("tool_calls")) is not list
                    or not 1<=len(task["tool_calls"])<=20
                    or len(workflow_id)+1+len(task["task_id"])>200):
                raise AgentRuntimeError("Invalid workflow node declaration.")
            spec=self.runtime._approved_spec(task["agent_id"])
            for call in task["tool_calls"]:
                if (type(call) is not dict or set(call)-{"tool","args"}
                        or type(call.get("tool")) is not str
                        or type(call.get("args",{})) is not dict
                        or call["tool"] not in spec["tools"]
                        or call["tool"] not in self.runtime._tools):
                    raise AgentRuntimeError("Workflow tool permission or shape invalid.")
        plan_sha=hashlib.sha256(_json(tasks).encode("utf-8")).hexdigest()
        with self.runtime._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT plan_sha256 FROM runtime_workflow_plans WHERE workflow_id=?",(workflow_id,)).fetchone()
            if row is None:
                if db.execute("SELECT 1 FROM runtime_tasks WHERE workflow_id=? LIMIT 1",(workflow_id,)).fetchone():
                    raise AgentRuntimeError("Legacy workflow lacks a pinned plan; manual review required.")
                db.execute("INSERT INTO runtime_workflow_plans VALUES (?,?)",(workflow_id,plan_sha))
            elif row[0]!=plan_sha:
                raise AgentRuntimeError("Workflow ID conflicts with pinned plan.")
        by_id = {t["task_id"]: t for t in tasks}
        results: dict[str, RuntimeTaskResult] = {}
        blocked: list[str] = []
        for node_id in order:
            task = by_id[node_id]
            deps = list(task.get("depends_on", []))
            if any(d in blocked or d not in results or results[d].status != "COMPLETED" for d in deps):
                blocked.append(node_id)
                continue
            dependency_outputs = {d: dict(results[d].output) for d in deps}
            payload = dict(task.get("inputs", {}))
            payload["dependency_outputs"] = dependency_outputs
            task_id = self.runtime.submit_task(
                str(task["agent_id"]), payload, task.get("tool_calls", []),
                idempotency_key=f"{workflow_id}:{node_id}", workflow_id=workflow_id)
            result = self.runtime.run_task(task_id, dependency_outputs)
            results[node_id] = result
            for downstream in tasks:
                if node_id in downstream.get("depends_on", []):
                    with self.runtime._connect() as db:
                        message_id=str(uuid.uuid5(uuid.NAMESPACE_URL,
                            _json([workflow_id,node_id,downstream["task_id"]])))
                        db.execute("""INSERT OR IGNORE INTO agent_messages
                            (message_id,workflow_id,from_agent,to_agent,task_id,payload_json,created_at)
                            VALUES(?,?,?,?,?,?,?)""",
                            (message_id, workflow_id, result.agent_id,
                             str(downstream["agent_id"]), task_id,
                             _json({"status": result.status, "output": result.output,
                                    "error": result.error}), _now()))
        return {"workflow_id": workflow_id, "order": order,
                "results": {key: asdict(value) for key, value in results.items()},
                "blocked_tasks": blocked,
                "status": "COMPLETED" if not blocked and all(r.status == "COMPLETED" for r in results.values()) else "PARTIAL_OR_FAILED"}


def register_core_local_tools(runtime: AgentRuntime, engine: Any) -> list[str]:
    """Register safe local adapters backed by TITAN's existing learning services.

    Network access, broker actions, shell execution, arbitrary file writes and
    test/backtest subprocesses are intentionally not registered by default.
    """
    from .agents import DEFAULT_SPECIALIST_AGENTS

    def _read_memory(args: Mapping[str, Any], context: ToolExecutionContext) -> Any:
        query = str(args.get("query", "")).strip()
        limit = int(args.get("limit", 10))
        if not query:
            raise ValueError("query is required")
        if not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")
        return [{"learning_id": item.learning_id, "topic": item.topic,
                 "content": item.content, "source": item.source,
                 "confidence": item.confidence, "evidence": item.evidence}
                for item in engine.store.search_learnings(query, limit=limit)]

    def _propose_learning(args: Mapping[str, Any], context: ToolExecutionContext) -> Any:
        required = ("topic", "content", "source", "evidence")
        if any(not str(args.get(key, "")).strip() for key in required):
            raise ValueError("topic, content, source and evidence are required")
        record = engine.learn(topic=str(args["topic"]), content=str(args["content"]),
            source=f"agent:{context.agent_id}:{args['source']}", evidence=str(args["evidence"]),
            confidence=float(args.get("confidence", 0.5)),
            tags=tuple(str(x) for x in args.get("tags", ["agent-runtime"])))
        return {"learning_id": record.learning_id, "status": "RECORDED", "topic": record.topic}

    def _proposal(args: Mapping[str, Any], context: ToolExecutionContext) -> Any:
        required = ("title", "description", "rationale", "expected_benefit")
        if any(not str(args.get(key, "")).strip() for key in required):
            raise ValueError("title, description, rationale and expected_benefit are required")
        proposal = engine.propose_improvement(
            title=str(args["title"]), description=str(args["description"]),
            rationale=str(args["rationale"]), expected_benefit=str(args["expected_benefit"]),
            risk_level=str(args.get("risk_level", "MEDIUM")))
        return {"proposal_id": proposal.proposal_id, "status": proposal.status,
                "risk_level": proposal.risk_level}

    def _agent_status(args: Mapping[str, Any], context: ToolExecutionContext) -> Any:
        return [{"agent_id": agent.agent_id, "purpose": agent.purpose}
                for agent in DEFAULT_SPECIALIST_AGENTS]

    def _report(args: Mapping[str, Any], context: ToolExecutionContext) -> Any:
        title = str(args.get("title", "")).strip()
        if not title:
            raise ValueError("report title is required")
        body = args.get("body", {})
        if not isinstance(body, Mapping):
            raise ValueError("report body must be a JSON object")
        # Returned in the task artefact only; never writes to an arbitrary path.
        return {"title": title, "body": _json_safe(dict(body)),
                "dependency_outputs": _json_safe(dict(context.dependency_outputs)),
                "created_by": context.agent_id, "task_id": context.task_id}

    adapters: dict[str, Callable[[Mapping[str, Any], ToolExecutionContext], Any]] = {
        "knowledge_base_read": _read_memory,
        "learning_memory_read": _read_memory,
        "learning_memory_propose": _propose_learning,
        "proposal_store": _proposal,
        "agent_status_read": _agent_status,
        "report_writer": _report,
    }
    for name, handler in adapters.items():
        runtime.register_tool(name, handler)
    return list(adapters)
