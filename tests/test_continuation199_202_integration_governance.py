"""Continuation 199–202: bounded offline orchestration and governance."""
from datetime import datetime, timezone
from itertools import repeat
from pathlib import Path
import runpy

import pytest

from nexus_titan.core.master_integration import MasterTradingOrchestrator
from nexus_titan.evolve.research import EvolveResearch, ResearchNote
from nexus_titan.diagnostics.stage224_final_audit import _valid_evidence, safe_stage224_evidence_template
from nexus_titan.self_improvement.agent_runtime import AgentRuntimeError

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("flag", [1, "yes", None, []])
def test_master_staging_flag_never_coerced(flag):
    master = object.__new__(MasterTradingOrchestrator)
    with pytest.raises(ValueError, match="explicit boolean"):
        master.run_cycle(state=None, proposals=(), risk_request=None, execution_request=None,
                         expected_edge_bps=0, stage_virtual_order=flag)


@pytest.mark.parametrize("edge", [float("nan"), True, 10**1000, -1000001])
def test_master_numeric_edge_is_bounded(edge):
    master = object.__new__(MasterTradingOrchestrator)
    with pytest.raises(ValueError, match="expected_edge_bps"):
        master.run_cycle(state=None, proposals=(), risk_request=None, execution_request=None,
                         expected_edge_bps=edge)


def test_evidence_iterable_bounded_before_inspection():
    master = object.__new__(MasterTradingOrchestrator)
    with pytest.raises(ValueError, match="exceeds 256"):
        master.run_cycle_from_verified_evidence(state=None, evidence_envelopes=repeat(None),
            risk_request=None, execution_request=None, expected_edge_bps=0)


def test_wrong_evidence_type_fails_closed():
    master = object.__new__(MasterTradingOrchestrator)
    with pytest.raises(ValueError, match="typed specialist"):
        master.run_cycle_from_verified_evidence(state=None, evidence_envelopes=[None],
            risk_request=None, execution_request=None, expected_edge_bps=0)


@pytest.mark.parametrize("target", [" Risk Controls ", "RISK-CONTROLS", "LIVE TRADING",
    "ＰＥＲＭＩＳＳＩＯＮＳ", "live.trading", "   "])
def test_protected_research_target_aliases_rejected(target):
    research = EvolveResearch()
    with pytest.raises(ValueError):
        research.propose(name="QA", hypothesis="test", target=target)
    assert research.experiment_count == 0


@pytest.mark.parametrize("value", [None, 1, "", "x"*513])
def test_invalid_research_note_title(value):
    with pytest.raises(ValueError):
        ResearchNote(value, "hypothesis", "fixture")


@pytest.mark.parametrize("scope,complete", [("TARGETED", False), ("BOUNDED_FULL", True)])
def test_zero_executed_cases_cannot_claim_completed_run(scope, complete):
    e = safe_stage224_evidence_template()
    e.update(run_scope=scope, full_suite_run_completed=complete, local_pytest_skipped=5)
    ok, issues = _valid_evidence(e)
    assert not ok and any("no executed" in x for x in issues)


@pytest.fixture
def runtime():
    cls = runpy.run_path(str(ROOT / "tests/test_phase6_agent_runtime.py"))["Phase6AgentRuntimeTests"]
    f = cls()
    f.setUp()
    try:
        f._approve()
        yield f.runtime
    finally:
        f.tearDown()


def test_adapter_cannot_mutate_later_call_context(runtime):
    observed = []
    def first(args, ctx):
        ctx.inputs["value"] = "modified"
        ctx.dependency_outputs["upstream"]["value"] = "modified"
        return {"ok": True}
    def second(args, ctx):
        observed.append((ctx.inputs["value"], ctx.dependency_outputs["upstream"]["value"]))
        return {"ok": True}
    runtime.register_tool("approved_research_sources", first)
    runtime.register_tool("report_writer", second)
    t = runtime.submit_task("RESEARCH_SPECIALIST", {"value":"original"},
        [{"tool":"approved_research_sources"}, {"tool":"report_writer"}])
    assert runtime.run_task(t, {"upstream":{"value":"original"}}).status == "COMPLETED"
    assert observed == [("original", "original")]


def test_persisted_bad_later_call_rejected_before_first_adapter(runtime):
    invoked = []
    runtime.register_tool("report_writer", lambda args, ctx: invoked.append(1) or {})
    t = runtime.submit_task("RESEARCH_SPECIALIST", {}, [{"tool":"report_writer"}])
    with runtime._connect() as db:
        db.execute("UPDATE runtime_tasks SET calls_json=? WHERE task_id=?",
            ('[{"tool":"report_writer","args":{}},{"tool":"report_writer","args":[]}]', t))
    assert runtime.run_task(t).status == "FAILED"
    assert invoked == []


@pytest.mark.parametrize("consume", [1, "yes", None])
def test_inbox_consumption_flag_must_be_explicit(runtime, consume):
    with pytest.raises(AgentRuntimeError, match="explicit boolean"):
        runtime.inbox("RESEARCH_SPECIALIST", consume=consume)
