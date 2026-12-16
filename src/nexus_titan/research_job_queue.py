"""Local research queue. No broker or execution permissions."""
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager

KINDS = frozenset(("fo_walkforward", "backtest", "contract_batch", "archive_review", "agent_evaluation", "session_review"))

class ResearchQueue:
    def __init__(self, path):
        self.path = str(path)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS research_jobs (
                id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL, dataset TEXT NOT NULL, state TEXT NOT NULL,
                lease TEXT, deadline REAL, result TEXT, created REAL NOT NULL)""")

            existing = {r["name"] for r in db.execute("PRAGMA table_info(research_jobs)")}
            for column, ddl in (("attempts", "INTEGER NOT NULL DEFAULT 0"),
                                ("retry_limit", "INTEGER NOT NULL DEFAULT 0"),
                                ("due", "INTEGER NOT NULL DEFAULT 0"),
                                ("pin", "TEXT")):
                if column not in existing:
                    db.execute(f"ALTER TABLE research_jobs ADD COLUMN {column} {ddl}")
            db.execute("CREATE INDEX IF NOT EXISTS research_due ON research_jobs(state,due,created)")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def submit(self, kind, dataset, request_key, *, due=0, retry_limit=0, pin=None, max_pending=None):
        if (type(due) is not int or not 0 <= due <= 253402300799
                or type(retry_limit) is not int or not 0 <= retry_limit <= 2
                or (retry_limit and pin is None)
                or (pin is not None and (type(pin) is not str or not re.fullmatch("[a-f0-9]{64}", pin)))):
            raise ValueError("Invalid schedule or input digest")
        if kind not in KINDS:
            raise ValueError("Unsupported research job")
        for value in (dataset, request_key):
            if not isinstance(value, str) or not 1 <= len(value) <= 128 or not all(
                c.isascii() and (c.isalnum() or c in "_-") for c in value
            ):
                raise ValueError("Invalid identifier")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM research_jobs WHERE request_key=?", (request_key,)).fetchone()
            if row:
                if tuple(row[k] for k in ("kind", "dataset", "due", "retry_limit", "pin")) != (
                        kind, dataset, due, retry_limit, pin):
                    raise ValueError("Idempotency conflict")
                return row["id"]
            if max_pending is not None:
                if type(max_pending) is not int or max_pending < 1:
                    raise ValueError("Invalid pending limit")
                count = db.execute("SELECT COUNT(*) FROM research_jobs WHERE state IN ('queued','running')").fetchone()[0]
                if count >= max_pending:
                    raise OverflowError("Pending limit reached")
            job = uuid.uuid4().hex
            db.execute("INSERT INTO research_jobs (id,request_key,kind,dataset,state,created,due,retry_limit,pin) VALUES (?,?,?,?,?,?,?,?,?)",
                       (job, request_key, kind, dataset, "queued", time.time(), due, retry_limit, pin))
            return job

    def claim(self, lease_seconds=300, *, datasets=None, kinds=None):
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("Invalid lease")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            # Only digest-bound offline jobs may opt into a bounded crash retry.
            db.execute("""UPDATE research_jobs SET
                state=CASE WHEN attempts<=retry_limit AND pin IS NOT NULL THEN 'queued' ELSE 'failed' END,
                lease=NULL, deadline=NULL WHERE state='running' AND deadline<=?""", (now,))
            sql = "SELECT * FROM research_jobs WHERE state='queued' AND due<=?"
            parameters = [now]
            for field, allowed in (("dataset", datasets), ("kind", kinds)):
                if allowed is not None:
                    if not allowed:
                        return None
                    sql += f" AND {field} IN (" + ",".join("?" for _ in allowed) + ")"
                    parameters.extend(allowed)
            row = db.execute(sql + " ORDER BY created,id LIMIT 1", parameters).fetchone()
            if row is None:
                return None
            lease = uuid.uuid4().hex
            db.execute("UPDATE research_jobs SET state='running',attempts=attempts+1,lease=?,deadline=? WHERE id=?",
                       (lease, now + lease_seconds, row["id"]))
            return dict(id=row["id"], kind=row["kind"], dataset=row["dataset"], lease=lease, pin=row["pin"])

    def finish(self, job, lease, result, *, success):
        if type(success) is not bool:
            raise ValueError("Invalid outcome")
        payload = json.dumps(result, allow_nan=False, sort_keys=True)
        if len(payload.encode()) > 65536:
            raise ValueError("Result too large")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""UPDATE research_jobs SET state=?,result=?,lease=NULL,deadline=NULL
                WHERE id=? AND state='running' AND lease=? AND deadline>?""",
                ("succeeded" if success else "failed", payload, job, lease, time.time()))
            return cursor.rowcount == 1

    def cancel(self, job):
        with self._db() as db:
            return db.execute("UPDATE research_jobs SET state='cancelled',lease=NULL,deadline=NULL WHERE id=? AND state='queued'", (job,)).rowcount == 1

    def status(self, job):
        with self._db() as db:
            row = db.execute("SELECT id,kind,dataset,state,result,attempts,due,pin FROM research_jobs WHERE id=?", (job,)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["result"] = json.loads(result["result"]) if result["result"] is not None else None
            result["live_trading_authorized"] = False
            result["paper_order_authorized"] = False
            return result
