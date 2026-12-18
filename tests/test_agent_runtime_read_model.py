"""Read-only ACE task outcome scorecard, no real owner or trading authority."""
from pathlib import Path
import runpy

import pytest

from nexus_titan.dashboard.agent_runtime_read_model import AgentRuntimeReadModel
from nexus_titan.dashboard.api_service import DashboardBackendService
from nexus_titan.self_improvement import LearningStore,TitanEvolveEngine
from nexus_titan.virtual.order_manager import VirtualAccount


@pytest.fixture
def setup():
    cls=runpy.run_path(str(Path(__file__).parent/"test_phase6_agent_runtime.py"))["Phase6AgentRuntimeTests"]
    f=cls()
    f.setUp()
    try:
        f._approve(tools=["report_writer"])
        f._approve("IDLE_SPECIALIST",["report_writer"])
        yield f
    finally:
        f.tearDown()


def test_registered_without_tasks_is_not_working(setup):
    report=AgentRuntimeReadModel(setup.runtime).snapshot()
    assert report["status"]=="LOCAL_TASK_METRICS_ONLY"
    assert len(report["agents"])==2
    assert all(a["evidence_status"]=="NO_TASK_EVIDENCE" and a["terminal_success_pct"] is None for a in report["agents"])
    assert report["all_deployed_agents_verified"] is False


def test_measured_status_denominators_and_no_private_payload(setup):
    r=setup.runtime
    r.register_tool("report_writer",lambda a,c:{"private":"fixture-hidden"})
    ids=[r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}]) for _ in range(5)]
    r.run_task(ids[0])
    with r._connect() as db:
        for tid,status in zip(ids[1:],("FAILED","BLOCKED","RUNNING","PENDING")):
            db.execute("UPDATE runtime_tasks SET status=? WHERE task_id=?",(status,tid))
    result=AgentRuntimeReadModel(r).snapshot()
    o=result["overall"]
    assert o["total_tasks"]==5 and o["terminal_tasks"]==3
    assert o["terminal_success_pct"]==33.33 and o["completion_pct"]==20
    assert o["pending"]==o["running"]==o["failed"]==o["blocked"]==1
    assert "fixture-hidden" not in str(result)
    assert "Test Owner" not in str(result)
    assert result["paper_order_actions_enabled"] is result["live_trading_enabled"] is False


@pytest.mark.parametrize("column,value",[("status","UNKNOWN"),("attempts",-1),("duration_ms",float("inf"))],
                         ids=("status","attempts","duration"))
def test_corrupt_task_metrics_fail_closed(setup,column,value):
    r=setup.runtime
    r.register_tool("report_writer",lambda a,c:{})
    tid=r.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}])
    with r._connect() as db:
        db.execute("UPDATE runtime_tasks SET "+column+"=? WHERE task_id=?",(value,tid))
    result=AgentRuntimeReadModel(r).snapshot()
    assert result["status"]=="BLOCKED_LOCAL_EVIDENCE"
    assert result["overall"] is result["agents"] is None


def test_missing_runtime_db_not_created(setup):
    read=AgentRuntimeReadModel(setup.runtime)
    setup.db_path.unlink()
    assert read.snapshot()["status"]=="BLOCKED_LOCAL_EVIDENCE"
    assert not setup.db_path.exists()


def test_dashboard_opt_in_keeps_agent_and_trading_reports_separate(setup,tmp_path):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"evolve.sqlite"))
    account=VirtualAccount("ACE-DASH",50000)
    unattached=DashboardBackendService(account,evolve_engine=engine)
    assert unattached.get_agent_runtime_status()["status"]=="NOT_ATTACHED"
    service=DashboardBackendService(account,evolve_engine=engine,
                                    agent_runtime_dashboard=AgentRuntimeReadModel(setup.runtime))
    report=service.get_system_telemetry()
    assert report["agent_runtime"]["status"]=="LOCAL_TASK_METRICS_ONLY"
    assert report["selected_fo"]["status"]=="NOT_ATTACHED"
    assert account.orders=={}
