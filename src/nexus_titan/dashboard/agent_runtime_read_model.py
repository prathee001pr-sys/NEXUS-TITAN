"""Read-only measured ACE task outcomes, separate from built-in EVOLVE roster."""
from __future__ import annotations

from contextlib import closing
import math
from pathlib import Path
import re
import sqlite3
import time

from nexus_titan.self_improvement.agent_runtime import AgentRuntime

MAX_AGENTS=100
MAX_TASKS=100000
IDENTITY=re.compile(r"[A-Z][A-Z0-9_]{2,63}")
STATES=("PENDING","RUNNING","COMPLETED","FAILED","BLOCKED")


def _base(status):
    return {"schema":"titan.dashboard.agent-runtime.v1","status":status,
            "source":"LOCAL_ACE_TASK_RECORDS_ONLY","agents":None,"overall":None,
            "owner_approval_authenticated":False,"all_deployed_agents_verified":False,
            "market_performance_verified":False,"strategy_promotion_authorized":False,
            "paper_order_actions_enabled":False,"live_trading_enabled":False,
            "broker_orders_transmitted":0}


def unattached_agent_runtime():
    return _base("NOT_ATTACHED")


def _counts():
    return dict(total_tasks=0,pending=0,running=0,completed=0,failed=0,blocked=0,
                tool_attempts=0)


def _summary(counts):
    terminal=counts["completed"]+counts["failed"]+counts["blocked"]
    return dict(counts,terminal_tasks=terminal,
                terminal_success_pct=round(100*counts["completed"]/terminal,2) if terminal else None,
                completion_pct=round(100*counts["completed"]/counts["total_tasks"],2) if counts["total_tasks"] else None)


class AgentRuntimeReadModel:
    """Only a host-supplied existing runtime; never creates a database or task."""
    def __init__(self,runtime):
        if type(runtime) is not AgentRuntime:
            raise ValueError("Explicit existing ACE runtime required")
        self._path=Path(runtime.db_path).absolute()

    def snapshot(self):
        try:
            path=self._path
            if not path.is_file() or any(p.is_symlink() for p in (path,*path.parents)):
                raise ValueError("Existing nonlinked runtime file required")
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=2,
                                         isolation_level=None)) as db:
                db.execute("PRAGMA query_only=ON")
                db.execute("PRAGMA trusted_schema=OFF")
                deadline=time.monotonic()+3
                db.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
                db.execute("BEGIN")
                roster=db.execute("SELECT agent_id FROM permanent_agent_registry ORDER BY agent_id LIMIT ?",(MAX_AGENTS+1,)).fetchall()
                if len(roster)>MAX_AGENTS:
                    raise ValueError("Roster budget exceeded")
                ids={row[0] for row in roster}
                if any(type(a) is not str or not IDENTITY.fullmatch(a) for a in ids):
                    raise ValueError("Invalid roster identity")
                total=db.execute("SELECT COUNT(*) FROM (SELECT 1 FROM runtime_tasks LIMIT ?)",(MAX_TASKS+1,)).fetchone()[0]
                if total>MAX_TASKS:
                    raise ValueError("Task budget exceeded")
                invalid=db.execute("""SELECT 1 FROM runtime_tasks WHERE
                    typeof(agent_id)!='text' OR length(agent_id)>64
                    OR typeof(status)!='text' OR status NOT IN ('PENDING','RUNNING','COMPLETED','FAILED','BLOCKED')
                    OR typeof(attempts)!='integer' OR attempts<0 OR attempts>60
                    OR typeof(duration_ms) NOT IN ('integer','real') OR duration_ms<0 OR duration_ms>1e12
                    LIMIT 1""").fetchone()
                if invalid:
                    raise ValueError("Invalid task accounting")
                groups=db.execute("""SELECT agent_id,status,COUNT(*),SUM(attempts)
                    FROM runtime_tasks GROUP BY agent_id,status LIMIT ?""",
                    (MAX_AGENTS*len(STATES)+1,)).fetchall()
                db.commit()
            if len(groups)>MAX_AGENTS*len(STATES):
                raise ValueError("Task group budget exceeded")
            counts={a:_counts() for a in ids}
            for agent,status,n,attempts in groups:
                if type(agent) is not str or not IDENTITY.fullmatch(agent) or status not in STATES:
                    raise ValueError("Invalid task group")
                row=counts.setdefault(agent,_counts())
                row["total_tasks"]+=n
                row[status.lower()]+=n
                row["tool_attempts"]+=attempts
            if len(counts)>MAX_AGENTS or sum(v["total_tasks"] for v in counts.values())!=total:
                raise ValueError("Task inventory incomplete")
            overall=_counts()
            for row in counts.values():
                for k,v in row.items():
                    overall[k]+=v
            result=_base("LOCAL_TASK_METRICS_ONLY")
            result["agents"]=[dict(agent_id=a,registry_entry_present=a in ids,
                evidence_status="NO_TASK_EVIDENCE" if not counts[a]["total_tasks"] else "TASK_RECORDS_PRESENT",
                **_summary(counts[a])) for a in sorted(counts)]
            result["overall"]=_summary(overall)
            return result
        except (sqlite3.Error,OSError,ValueError,TypeError,OverflowError):
            return _base("BLOCKED_LOCAL_EVIDENCE")
