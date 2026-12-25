"""Approved local agent runtime and workflow regressions; synthetic only."""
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


@pytest.mark.parametrize("raw",['{"x":1,"x":2}','{"x":NaN}','{"x":1e999}','{','['*2000+']'*2000],ids=("duplicate","nan","overflow","malformed","deep"))
def test_invalid_stored_json_fails_terminal_without_adapter(setup,raw):
    r=setup.runtime
    calls=[]
    r.register_tool("report_writer",lambda a,c:calls.append(1) or {})
    tid=r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}])
    with r._connect() as db:
        db.execute("UPDATE runtime_tasks SET input_json=? WHERE task_id=?",(raw,tid))
    result=r.run_task(tid)
    assert result.status=="FAILED" and result.attempts==0 and calls==[]
    assert r.run_task(tid).status=="FAILED"


def test_aggregate_output_budget_and_no_extra_retry(setup):
    r=setup.runtime
    calls=[]
    r.register_tool("report_writer",lambda a,c:calls.append(1) or {"x":"x"*600000},
                    retry_safe=True,max_attempts=3)
    tid=r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}]*2)
    result=r.run_task(tid)
    assert result.status=="FAILED" and result.attempts==2 and len(calls)==2


def test_adapter_error_does_not_persist_private_message(setup):
    r=setup.runtime
    def fail(a,c):
        raise ValueError("private-fixture-value")
    r.register_tool("report_writer",fail)
    tid=r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}])
    result=r.run_task(tid)
    assert result.status=="FAILED"
    assert "private-fixture-value" not in result.error
    assert "private-fixture-value" not in str(r.task_events(tid))


def graph():
    return [{"task_id":"a","agent_id":"RESEARCH_SPECIALIST","tool_calls":[{"tool":"report_writer"}]},
            {"task_id":"b","agent_id":"RESEARCH_SPECIALIST","depends_on":["a"],
             "tool_calls":[{"tool":"report_writer"}]}]


def test_workflow_replay_after_restart_never_duplicates_adapter_or_message(setup):
    calls=[]
    r=setup.runtime
    def report(a,c):
        calls.append(c.task_id)
        return {"ok":True}
    r.register_tool("report_writer",report)
    first=AgentWorkflowCoordinator(r).execute_workflow(graph(),workflow_id="fixed")
    assert first["status"]=="COMPLETED"
    other=AgentRuntime(setup.db_path)
    other.register_tool("report_writer",report)
    assert len(other.inbox("RESEARCH_SPECIALIST",consume=True))==1
    replay=AgentWorkflowCoordinator(other).execute_workflow(graph(),workflow_id="fixed")
    assert replay==first and len(calls)==2
    assert other.inbox("RESEARCH_SPECIALIST")==[]


@pytest.mark.parametrize("change",["unknown-agent","bad-tool","bad-input","duplicate-dep","numeric-id"])
def test_bad_later_node_preflight_before_any_adapter(setup,change):
    calls=[]
    r=setup.runtime
    r.register_tool("report_writer",lambda a,c:calls.append(1) or {})
    tasks=graph()
    if change=="unknown-agent":
        tasks[1]["agent_id"]="UNKNOWN_AGENT"
    elif change=="bad-tool":
        tasks[1]["tool_calls"]=[{"tool":"shell_execution"}]
    elif change=="bad-input":
        tasks[1]["inputs"]=[]
    elif change=="duplicate-dep":
        tasks[1]["depends_on"]=["a","a"]
    else:
        tasks[1]["task_id"]=123
    with pytest.raises(AgentRuntimeError):
        AgentWorkflowCoordinator(r).execute_workflow(tasks,workflow_id="fixed")
    assert calls==[] and r.metrics()["overall"]["total_tasks"]==0


def test_changed_graph_cannot_extend_old_workflow(setup):
    calls=[]
    r=setup.runtime
    r.register_tool("report_writer",lambda a,c:calls.append(1) or {})
    coordinator=AgentWorkflowCoordinator(r)
    coordinator.execute_workflow(graph(),workflow_id="fixed")
    changed=graph()+[dict(task_id="c",agent_id="RESEARCH_SPECIALIST",
                         tool_calls=[{"tool":"report_writer"}])]
    with pytest.raises(AgentRuntimeError,match="pinned plan"):
        coordinator.execute_workflow(changed,workflow_id="fixed")
    assert len(calls)==2


def test_legacy_workflow_requires_review(setup):
    r=setup.runtime
    r.register_tool("report_writer",lambda a,c:{})
    r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}],workflow_id="legacy")
    with pytest.raises(AgentRuntimeError,match="manual review"):
        AgentWorkflowCoordinator(r).execute_workflow(graph(),workflow_id="legacy")
