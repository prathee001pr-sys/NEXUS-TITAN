"""Continuation 163–166: actual EVOLVE service integration, offline only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from pathlib import Path

import pytest

from nexus_titan.self_improvement.experimentation import StrategyComparison, StrategyEvidence, StrategyExperimentRunner
from nexus_titan.research.v6_strategies import AVAILABLE_STRATEGIES
from nexus_titan.self_improvement.adaptive import StrategyEvidenceRegistry
from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine
from nexus_titan.self_improvement.code_proposals import CodeChangeProposalManager


def comparison():
    keys=list(AVAILABLE_STRATEGIES)
    base=StrategyEvidence(keys[0],"baseline",1.0,40,2.0,"ROBUST_CANDIDATE",(1.0,1.0,1.0))
    candidate=StrategyEvidence(keys[1],"candidate",2.0,40,2.0,"ROBUST_CANDIDATE",(2.0,2.0,2.0))
    return StrategyComparison(base,candidate,40,True,())


@pytest.mark.parametrize("field,value", [
    ("compounded_oos_return_pct",float("nan")),
    ("compounded_oos_return_pct",float("inf")),
    ("worst_fold_drawdown_pct",-1),
    ("worst_fold_drawdown_pct",3),
    ("total_oos_trades",True),
    ("total_oos_trades",29),
    ("fold_returns_pct",(1.0,float("nan"),1.0)),
    ("fold_returns_pct",(1.0,)),
    ("cost_model","FLAT_BROKERAGE"),
    ("instrument_type","FUTURES"),
    ("validation_verdict","INSUFFICIENT_DATA"),
    ("compounded_oos_return_pct",0),
])
def test_163_rechecks_comparison_before_proposal(tmp_path,field,value):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"e.db"))
    comp=comparison()
    bad=replace(comp,candidate=replace(comp.candidate,**{field:value}))
    with pytest.raises(PermissionError):
        StrategyExperimentRunner.create_improvement_proposal(engine,bad)
    assert engine.get_status()["proposals"]==0


def test_163_good_comparison_stores_proposal_not_skill(tmp_path):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"e.db"))
    prop=StrategyExperimentRunner.create_improvement_proposal(engine,comparison())
    assert prop.status=="PROPOSED"
    assert engine.get_status()["active_skills"]==0


@pytest.mark.parametrize("field,value", [
    ("strategy_key",None),("regime",True),("source","x"*1001),
    ("observations",10_000_001),("net_return_pct",10**1000),
    ("sharpe_ratio",float("inf")),
])
def test_164_bounded_learning_registry(tmp_path,field,value):
    registry=StrategyEvidenceRegistry(tmp_path/"e.db")
    args=dict(strategy_key="ema",regime="RANGING",source="synthetic",observations=40,
              net_return_pct=2.0,max_drawdown_pct=1.0,sharpe_ratio=1.0)
    args[field]=value
    with pytest.raises(ValueError):
        registry.record(**args)
    assert registry.recommend("RANGING").status=="NO_RECOMMENDATION"


def test_164_invalid_persisted_aggregate_not_recommended(tmp_path):
    registry=StrategyEvidenceRegistry(tmp_path/"e.db")
    row=registry.record("ema","RANGING",40,2.0,1.0,1.0,"synthetic")
    with registry._connect() as db:
        db.execute("UPDATE strategy_regime_evidence SET net_return_pct=? WHERE observation_id=?",
                   (float("inf"),row.observation_id))
    assert registry.recommend("RANGING").status=="NO_RECOMMENDATION"


def test_164_regime_normalized(tmp_path):
    registry=StrategyEvidenceRegistry(tmp_path/"e.db")
    registry.record("ema","RANGING",40,2.0,1.0,1.0,"synthetic")
    assert registry.recommend(" ranging ").strategy_key=="ema"


def validated(engine):
    prop=engine.propose_improvement("Research","offline","test","review only")
    engine.record_experiment(prop.proposal_id,1,2,"return",40,True,True)
    return prop


def test_165_concurrent_promotion_only_one_metadata_transition(tmp_path):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"e.db"))
    prop=validated(engine)
    barrier=Barrier(2)
    def promote():
        barrier.wait(timeout=10)
        try:
            engine.approve_and_promote_skill(prop.proposal_id,"research","offline","review","owner")
            return True
        except PermissionError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _:promote(),range(2)))==[False,True]
    assert engine.get_status()["active_skills"]==1
    with pytest.raises(ValueError):
        engine.record_experiment(prop.proposal_id,1,2,"return",40,True,True)


def test_165_failed_experiment_write_rolls_back(tmp_path):
    engine=TitanEvolveEngine(LearningStore(tmp_path/"e.db"))
    prop=engine.propose_improvement("Research","offline","test","review only")
    with engine.store._connect() as db:
        db.execute("CREATE TRIGGER fail_experiment_audit BEFORE INSERT ON audit_log WHEN NEW.event='EXPERIMENT_PASS' BEGIN SELECT RAISE(ABORT,'audit failed'); END")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        engine.record_experiment(prop.proposal_id,1,2,"return",40,True,True)
    assert engine.get_status()["experiments"]==0
    with engine.store._connect() as db:
        assert db.execute("SELECT status FROM proposals WHERE proposal_id=?",(prop.proposal_id,)).fetchone()[0]=="PROPOSED"


def code_candidate(tmp_path):
    target=tmp_path/"src/nexus_titan/research/example.py"
    target.parent.mkdir(parents=True)
    target.write_text("def signal(): return 0\n",encoding="utf-8")
    manager=CodeChangeProposalManager(tmp_path/"e.db")
    item=manager.propose(tmp_path,"src/nexus_titan/research/example.py","def signal(): return 1\n","offline")
    return manager,item,target


def test_166_tampered_candidate_cannot_be_accepted(tmp_path):
    manager,item,target=code_candidate(tmp_path)
    with manager._connect() as db:
        db.execute("UPDATE code_change_proposals SET candidate_source=? WHERE change_id=?",
                   ("def signal(): return 2",item.change_id))
    with pytest.raises(ValueError,match="digest"):
        manager.mark_reviewed(item.change_id,"owner",True)
    assert target.read_text()=="def signal(): return 0\n"


def test_166_concurrent_review_only_one_transition(tmp_path):
    manager,item,target=code_candidate(tmp_path)
    barrier=Barrier(2)
    def review():
        barrier.wait(timeout=10)
        try:
            return manager.mark_reviewed(item.change_id,"owner",True).status
        except ValueError:
            return "BLOCKED"
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _:review(),range(2)))==["ACCEPTED_FOR_MANUAL_MERGE","BLOCKED"]
    assert target.read_text()=="def signal(): return 0\n"


def test_166_bounded_candidate_source(tmp_path):
    manager,item,target=code_candidate(tmp_path)
    with pytest.raises(ValueError):
        manager.propose(tmp_path,item.relative_path,"#"+"x"*200001,"offline")
