"""Continuations 211–214: offline EVOLVE and approved-agent evidence hardening."""
from dataclasses import replace
from datetime import datetime, tzinfo
from pathlib import Path
import runpy

import pytest

from nexus_titan.data.stage211_evolve_candidate import audit_evolve_candidate
from nexus_titan.data.stage212_evolve_review import audit_evolve_review
from nexus_titan.data.stage213_evolve_holdout import audit_evolve_holdout
from nexus_titan.data.stage215_evolve_no_go_gate import evaluate_evolve_safety_no_go
from nexus_titan.self_improvement.agent_runtime import AgentRuntimeError

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def evolve():
    return runpy.run_path(str(ROOT/"tests/test_stage211_215_batch.py"))


@pytest.mark.parametrize("char", ["\u202e", "\u200b", "\x01", "\ud800"])
def test_candidate_rejects_hidden_or_invalid_control_text(evolve,char):
    c=evolve["sample_candidate"]()
    assert not audit_evolve_candidate(replace(c,hypothesis=c.hypothesis+char)).eligible_for_offline_research


@pytest.mark.parametrize("alias", ["RESEARCHER_1", "researcher-1", "researcher.1", "researcher1"])
def test_reviewer_alias_is_not_independent(evolve,alias):
    c=evolve["sample_candidate"]()
    r=replace(evolve["sample_review"](c),reviewer_id=alias)
    assert not audit_evolve_review(c,r).eligible_for_offline_research


@pytest.mark.parametrize("flag", [True, 0, "false", None])
def test_standalone_review_rejects_autonomy_request(evolve,flag):
    c=evolve["sample_candidate"]()
    assert not audit_evolve_review(c,evolve["sample_review"](c),autonomous_requested=flag).eligible_for_offline_research


class BrokenClock(tzinfo):
    def utcoffset(self, dt):
        raise RuntimeError("invalid clock")


def test_invalid_holdout_timezone_fails_closed(evolve):
    a=evolve["all_valid"]()
    p=list(a["observations"])
    p[2]=replace(p[2],observed_at=datetime(2024,1,4,tzinfo=BrokenClock()))
    r=audit_evolve_holdout(tuple(p),candidate=a["candidate_receipt"],review=a["review_receipt"])
    assert not r.eligible_for_offline_research and r.blockers


@pytest.mark.parametrize("receipt,field,value", [
    ("candidate_receipt","eligible_for_offline_research",1),
    ("candidate_receipt","risk_change_authorized",0),
    ("review_receipt","reviewer_identity_authenticated",0),
    ("review_receipt","eligible_for_offline_research",1),
    ("holdout","real_market_verified",0),
    ("holdout","train_count",2.0),
    ("holdout","holdout_net_pnl",30),
    ("veto","eligible_for_offline_risk_review",1),
    ("veto","independent_runtime_risk_engine_verified",0),
])
def test_no_go_gate_rejects_equality_coercion(evolve,receipt,field,value):
    a=evolve["all_valid"]()
    a[receipt]=replace(a[receipt],**{field:value})
    r=evaluate_evolve_safety_no_go(**a)
    assert not r.eligible_for_internal_offline_research_review
    assert not r.live_trading_authorized and not r.risk_limits_change_authorized


@pytest.fixture
def agent_fixture():
    cls=runpy.run_path(str(ROOT/"tests/test_phase6_agent_runtime.py"))["Phase6AgentRuntimeTests"]
    f=cls()
    f.setUp()
    try:
        f._approve()
        yield f
    finally:
        f.tearDown()


@pytest.mark.parametrize("column,value",[
    ("version",2),("approved_by","Other Owner"),("creation_id","unknown"),
    ("specification_json","{}"),
])
def test_runtime_rejects_inconsistent_local_registry(agent_fixture,column,value):
    runtime=agent_fixture.runtime
    runtime.register_tool("report_writer",lambda args,ctx:{"ok":True})
    with runtime._connect() as db:
        db.execute("UPDATE permanent_agent_registry SET "+column+"=? WHERE agent_id=?",
                   (value,"RESEARCH_SPECIALIST"))
    with pytest.raises(AgentRuntimeError):
        runtime.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}])


def test_queued_agent_blocks_after_review_record_revoked(agent_fixture):
    runtime=agent_fixture.runtime
    calls=[]
    runtime.register_tool("report_writer",lambda args,ctx:calls.append(1) or {})
    task=runtime.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"report_writer"}])
    with runtime._connect() as db:
        db.execute("UPDATE agent_creation_records SET status='REJECTED' WHERE agent_id=?",
                   ("RESEARCH_SPECIALIST",))
    r=runtime.run_task(task)
    assert r.status=="FAILED" and calls==[]
