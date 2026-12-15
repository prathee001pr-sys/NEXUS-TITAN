"""Local research queue. No broker or execution permissions."""
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager

KINDS = frozenset(("backtest", "agent_evaluation", "session_review"))

class ResearchQueue:
    def __init__(self, path):
        self.path = str(path)
        with self._db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS research_jobs (
                id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL,
                kind TEXT NOT NULL, dataset TEXT NOT NULL, state TEXT NOT NULL,
                lease TEXT, deadline REAL, result TEXT, created REAL NOT NULL)""")

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def submit(self, kind, dataset, request_key):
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
                if (row["kind"], row["dataset"]) != (kind, dataset):
                    raise ValueError("Idempotency conflict")
                return row["id"]
            job = uuid.uuid4().hex
            db.execute("INSERT INTO research_jobs (id,request_key,kind,dataset,state,created) VALUES (?,?,?,?,?,?)",
                       (job, request_key, kind, dataset, "queued", time.time()))
            return job

    def claim(self, lease_seconds=300):
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("Invalid lease")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            # Expired work fails closed; explicit new request required to retry.
            db.execute("UPDATE research_jobs SET state='failed',lease=NULL,deadline=NULL WHERE state='running' AND deadline<=?", (now,))
            row = db.execute("SELECT * FROM research_jobs WHERE state='queued' ORDER BY created,id LIMIT 1").fetchone()
            if row is None:
                return None
            lease = uuid.uuid4().hex
            db.execute("UPDATE research_jobs SET state='running',lease=?,deadline=? WHERE id=?",
                       (lease, now + lease_seconds, row["id"]))
            return dict(id=row["id"], kind=row["kind"], dataset=row["dataset"], lease=lease)

    def finish(self, job, lease, result, *, success):
        if type(success) is not bool:
            raise ValueError("Invalid outcome")
        payload = json.dumps(result, allow_nan=False, sort_keys=True)
        if len(payload.encode()) > 65536:
            raise ValueError("Result too large")
        with self._db() as db:
            cursor = db.execute("""UPDATE research_jobs SET state=?,result=?,lease=NULL,deadline=NULL
                WHERE id=? AND state='running' AND lease=? AND deadline>?""",
                ("succeeded" if success else "failed", payload, job, lease, time.time()))
            return cursor.rowcount == 1

    def cancel(self, job):
        with self._db() as db:
            return db.execute("UPDATE research_jobs SET state='cancelled',lease=NULL,deadline=NULL WHERE id=? AND state='queued'", (job,)).rowcount == 1

    def status(self, job):
        with self._db() as db:
            row = db.execute("SELECT id,kind,dataset,state,result FROM research_jobs WHERE id=?", (job,)).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["result"] = json.loads(result["result"]) if result["result"] is not None else None
            result["live_trading_authorized"] = False
            result["paper_order_authorized"] = False
            return result
