"""Cooperative local runtime stop and output integrity regression."""
from pathlib import Path
import runpy

import pytest

from nexus_titan.self_improvement import AgentRuntime,AgentRuntimeError,AgentWorkflowCoordinator


@pytest.fixture
def setup():
    cls=runpy.run_path(str(Path(__file__).parent/"test_phase6_agent_runtime.py"))["Phase6AgentRuntimeTests"]
    f=cls()
    f.setUp()
    try:
        f._approve(tools=["report_writer"])
        yield f
    finally:
        f.tearDown()


def test_recovery_during_callback_prevents_next_adapter(setup):
    r=setup.runtime
    other=AgentRuntime(setup.db_path)
    calls=[]
    def adapter(a,c):
        calls.append(c.task_id)
        assert other.recover_interrupted_tasks()==1
        return {"ok":True}
    r.register_tool("report_writer",adapter)
    tid=r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}]*2)
    result=r.run_task(tid)
    assert result.status=="FAILED"
    assert "Interrupted task" in result.error
    assert calls==[tid]
    assert r.run_task(tid)==result and calls==[tid]


def test_invalid_return_value_never_reinvokes_callback(setup):
    r=setup.runtime
    calls=[]
    def adapter(a,c):
        calls.append(1)
        return {"bad":float("nan")}
    r.register_tool("report_writer",adapter,retry_safe=True,max_attempts=3)
    tid=r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}])
    result=r.run_task(tid)
    assert result.status=="FAILED" and result.attempts==1 and calls==[1]


def test_retry_safe_exception_can_still_retry(setup):
    r=setup.runtime
    calls=[]
    def adapter(a,c):
        calls.append(1)
        if len(calls)==1:
            raise ValueError("fixture transient")
        return {"ok":True}
    r.register_tool("report_writer",adapter,retry_safe=True,max_attempts=2)
    tid=r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}])
    result=r.run_task(tid)
    assert result.status=="COMPLETED" and result.attempts==2 and len(calls)==2


@pytest.mark.parametrize("raw",['{"x":1,"x":2}','{"x":NaN}'],ids=("duplicate","nonfinite"))
def test_corrupted_inbox_not_consumed(setup,raw):
    r=setup.runtime
    r.register_tool("report_writer",lambda a,c:{"ok":True})
    tasks=[{"task_id":"a","agent_id":"RESEARCH_SPECIALIST","tool_calls":[{"tool":"report_writer"}]},
           {"task_id":"b","agent_id":"RESEARCH_SPECIALIST","depends_on":["a"],
            "tool_calls":[{"tool":"report_writer"}]}]
    AgentWorkflowCoordinator(r).execute_workflow(tasks,workflow_id="fixture")
    with r._connect() as db:
        db.execute("UPDATE agent_messages SET payload_json=?",(raw,))
    with pytest.raises(AgentRuntimeError):
        r.inbox("RESEARCH_SPECIALIST",consume=True)
    with r._connect() as db:
        assert db.execute("SELECT COUNT(*) FROM agent_messages WHERE consumed_at IS NULL").fetchone()[0]==1
