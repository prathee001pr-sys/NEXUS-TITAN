"""Continuations 167–170: governed EVOLVE runtime and feedback regressions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event
from pathlib import Path
import json
import pytest
from nexus_titan.self_improvement.agent_creation import AgentCreationEngine
from nexus_titan.self_improvement.agent_runtime import AgentRuntime, AgentRuntimeError, register_core_local_tools
from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.research_sources import ResearchDocument
from nexus_titan.self_improvement.scheduler import ResearchScheduleStore, ScheduledResearchWorker


def spec(**changes):
    value = dict(agent_id="RESEARCH_SPECIALIST", name="Research", purpose="Offline research",
                 capabilities=["research"], tools=["report_writer"], inputs=["input"],
                 outputs=["output"], coordination_with=["EVOLUTION_MANAGER"],
                 acceptance_criteria=["Research only"])
    value.update(changes)
    return value


def approved(path, **changes):
    ace = AgentCreationEngine(path)
    item = ace.create_prototype(spec(**changes))
    ace.review_and_register(item.creation_id, approved=True, approved_by="Owner")
    return ace


@pytest.mark.parametrize("field,value", [
    ("version", True), ("version", "1"), ("version", 0),
    ("name", None), ("inputs", [1]), ("tools", ["report_writer"]*65),
    ("coordination_with", "EVOLUTION_MANAGER"),
    ("coordination_with", ["EVOLUTION_MANAGER","evolution_manager"]),
])
def test_167_invalid_declarative_spec(tmp_path, field, value):
    ace = AgentCreationEngine(tmp_path/"e.db")
    with pytest.raises(ValueError):
        ace.create_prototype(spec(**{field:value}))
    assert not ace.list_registry()


def test_167_tampered_prototype_revalidated(tmp_path):
    ace=AgentCreationEngine(tmp_path/"e.db")
    item=ace.create_prototype(spec())
    with ace._connect() as db:
        bad=dict(item.specification, capabilities=["live_trading"])
        db.execute("UPDATE agent_creation_records SET specification_json=? WHERE creation_id=?",
                   (json.dumps(bad),item.creation_id))
    with pytest.raises(PermissionError):
        ace.review_and_register(item.creation_id,approved=True,approved_by="Owner")
    assert not ace.list_registry()


def test_167_concurrent_create_only_one_active_record(tmp_path):
    ace=AgentCreationEngine(tmp_path/"e.db")
    barrier=Barrier(2)
    def attempt():
        barrier.wait(timeout=10)
        try:
            ace.create_prototype(spec())
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _:attempt(),range(2)))==[False,True]


def test_167_concurrent_review_only_one_transition(tmp_path):
    ace=AgentCreationEngine(tmp_path/"e.db")
    item=ace.create_prototype(spec())
    barrier=Barrier(2)
    def attempt():
        barrier.wait(timeout=10)
        try:
            ace.review_and_register(item.creation_id,approved=True,approved_by="Owner")
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _:attempt(),range(2)))==[False,True]
    assert len(ace.list_registry())==1


def runtimes(tmp_path):
    path=tmp_path/"e.db"
    approved(path)
    return AgentRuntime(path),AgentRuntime(path)


def submit(rt,**changes):
    args=dict(agent_id="RESEARCH_SPECIALIST",inputs={"x":1},
              tool_calls=[{"tool":"report_writer","args":{"x":1}}],idempotency_key="key")
    args.update(changes)
    return rt.submit_task(**args)


@pytest.mark.parametrize("changes", [
    {"inputs":{"x":2}},
    {"tool_calls":[{"tool":"report_writer","args":{"x":2}}]},
    {"workflow_id":"different"},
])
def test_168_idempotency_conflicting_payload_denied(tmp_path,changes):
    a,b=runtimes(tmp_path)
    for rt in (a,b):
        rt.register_tool("report_writer",lambda args,ctx:{})
    task=submit(a)
    assert submit(b)==task
    with pytest.raises(AgentRuntimeError,match="conflicts"):
        submit(b,**changes)


def test_168_two_runtimes_single_claim(tmp_path):
    a,b=runtimes(tmp_path)
    entered,release=Event(),Event()
    calls=[]
    def handler(args,ctx):
        calls.append(ctx.task_id)
        entered.set()
        assert release.wait(10)
        return {"ok":True}
    for rt in (a,b):
        rt.register_tool("report_writer",handler)
    task=submit(a)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(a.run_task,task)
        try:
            assert entered.wait(10)
            with pytest.raises(AgentRuntimeError,match="already running"):
                b.run_task(task)
        finally:
            release.set()
        assert future.result(timeout=10).status=="COMPLETED"
    assert b.run_task(task).status=="COMPLETED"
    assert calls==[task]


def test_168_concurrent_submit_same_payload(tmp_path):
    a,b=runtimes(tmp_path)
    for rt in (a,b):
        rt.register_tool("report_writer",lambda args,ctx:{})
    barrier=Barrier(2)
    def attempt(rt):
        barrier.wait(timeout=10)
        return submit(rt)
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids=list(pool.map(attempt,(a,b)))
    assert ids[0]==ids[1]
    assert a.metrics()["overall"]["total_tasks"]==1


def test_168_retry_requires_boolean(tmp_path):
    a,_=runtimes(tmp_path)
    with pytest.raises(AgentRuntimeError):
        a.register_tool("report_writer",lambda args,ctx:{},retry_safe="false")


def test_168_unknown_task_state_blocked(tmp_path):
    a,_=runtimes(tmp_path)
    a.register_tool("report_writer",lambda args,ctx:pytest.fail("must not execute"))
    task=submit(a)
    with a._connect() as db:
        db.execute("UPDATE runtime_tasks SET status='UNKNOWN' WHERE task_id=?",(task,))
    with pytest.raises(AgentRuntimeError,match="Unknown task state"):
        a.run_task(task)


def test_168_interrupted_terminal_state_cannot_be_overwritten(tmp_path):
    a,b=runtimes(tmp_path)
    a.register_tool("report_writer",lambda args,ctx:{})
    task=submit(a)
    with a._connect() as db:
        db.execute("UPDATE runtime_tasks SET status='RUNNING' WHERE task_id=?",(task,))
    assert b.recover_interrupted_tasks()==1
    with pytest.raises(AgentRuntimeError):
        a._finish(task,"COMPLETED",{},None,1,1.0)
    assert a.get_task(task).status=="FAILED"


def test_169_concurrent_versions_unique_and_monotonic(tmp_path):
    store=ResearchScheduleStore(tmp_path/"e.db")
    source=store.register_source("https://example.org/research")
    barrier=Barrier(2)
    def record(digest):
        barrier.wait(timeout=10)
        return store.record_content_version(source.source_id,digest,digest[:5])
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(record,("a"*64,"b"*64)))==[1,2]
    assert store.record_content_version(source.source_id,"a"*64,"another")==store.content_version(source.source_id,"a"*64)


@pytest.mark.parametrize("digest",[None,"z"*64,"A"*64,"a"*63])
def test_169_invalid_digest_denied(tmp_path,digest):
    store=ResearchScheduleStore(tmp_path/"e.db")
    source=store.register_source("https://example.org/research")
    with pytest.raises(ValueError):
        store.record_content_version(source.source_id,digest,"learning")


def test_169_orphan_source_denied(tmp_path):
    store=ResearchScheduleStore(tmp_path/"e.db")
    with pytest.raises(ValueError):
        store.record_content_version("missing","a"*64,"learning")


def test_concurrent_scheduled_workers_persist_one_learning(tmp_path):
    path = tmp_path / "evolve.sqlite"
    barrier = Barrier(2)

    class FixtureSource:
        def fetch(self, url):
            barrier.wait(timeout=5)
            return ResearchDocument("Offline evidence", " Synthetic prior observation. ", url)

    workers = [ScheduledResearchWorker(TitanEvolveEngine(LearningStore(path)), FixtureSource())
               for _ in range(2)]
    workers[0].store.register_source("https://example.org/research", topic="sample")
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    with ThreadPoolExecutor(max_workers=2) as pool:
        (first,), (second,) = list(pool.map(lambda worker: worker.run_due(now=now), workers))
    assert {first.status, second.status} == {"INGESTED", "SKIPPED_UNCHANGED"}
    assert first.content_sha256 == second.content_sha256
    assert len(LearningStore(path).list_learnings(topic="sample")) == 1
    assert workers[0].store.stats()["knowledge_versions"] == 1


def test_schedule_retry_rolls_back_learning_if_version_write_fails(tmp_path):
    path = tmp_path / "evolve.sqlite"

    class FixtureSource:
        def fetch(self, url):
            return ResearchDocument("Offline evidence", "Synthetic prior observation.", url)

    worker = ScheduledResearchWorker(TitanEvolveEngine(LearningStore(path)), FixtureSource())
    worker.store.register_source("https://example.org/research", topic="sample", interval_seconds=300)
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    with worker.store._connect() as db:
        db.execute("""CREATE TRIGGER simulate_write_failure BEFORE INSERT ON evolve_knowledge_versions
                    BEGIN SELECT RAISE(ABORT, 'private fixture detail'); END""")
    (failed,) = worker.run_due(now=now)
    assert failed.status == "ERROR" and failed.error == "IntegrityError"
    assert not worker.engine.store.list_learnings(topic="sample")
    assert worker.store.stats()["knowledge_versions"] == 0
    with worker.store._connect() as db:
        db.execute("DROP TRIGGER simulate_write_failure")
    recovered = ScheduledResearchWorker(TitanEvolveEngine(LearningStore(path)), FixtureSource())
    (success,) = recovered.run_due(now=now + timedelta(minutes=6))
    assert success.status == "INGESTED"
    assert len(recovered.engine.store.list_learnings(topic="sample")) == 1


def test_170_agent_retrieves_old_research_feedback(tmp_path):
    path=tmp_path/"e.db"
    engine=TitanEvolveEngine(LearningStore(path))
    old=engine.learn("volatility","Rare historical research feedback","manual","synthetic",0.4)
    for i in range(105):
        engine.learn("other",f"new record {i}","manual","synthetic",0.4)
    approved(path,tools=["learning_memory_read"])
    rt=AgentRuntime(path)
    register_core_local_tools(rt,engine)
    task=rt.submit_task("RESEARCH_SPECIALIST",{},[{"tool":"learning_memory_read","args":{"query":"RARE HISTORICAL","limit":1}}])
    result=rt.run_task(task)
    assert result.status=="COMPLETED"
    rows=result.output["tool_outputs"]["0:learning_memory_read"]
    assert rows[0]["learning_id"]==old.learning_id
    assert engine.get_status()["active_skills"]==0


@pytest.mark.parametrize("query,limit",[("x"*1001,1),("x",1001)])
def test_170_search_bounds(tmp_path,query,limit):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"e.db"))
    with pytest.raises(ValueError):
        engine.store.search_learnings(query,limit)
