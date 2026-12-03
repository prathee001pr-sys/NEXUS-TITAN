"""Fixed isolated 12-specialist evidence cycle, entirely fabricated/offline."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))

from nexus_titan.self_improvement import LearningStore,TitanEvolveEngine,EvolutionAgentCoordinator

EXPECTED={
    "KNOWLEDGE_DISCOVERY":("COMPLETED",),
    "DEEP_RESEARCH":("COMPLETED",),
    "LEARNING_MEMORY":("COMPLETED",),
    "SELF_ANALYSIS":("REVIEW_REQUIRED",),
    "INNOVATION":("PROPOSED",),
    "SELF_CODING":("PROPOSED_FOR_REVIEW",),
    "SKILL_DEVELOPMENT":("PROPOSED",),
    "EXPERIMENTATION":("PROMOTION_BLOCKED","ELIGIBLE_FOR_REVIEW"),
    "QUALITY_ASSURANCE":("INCOMPLETE_OR_FAILED",),
    "ADVERSARIAL_RED_TEAM":("CLEAR_WITHIN_CHECKED_SCOPE",),
    "EVOLUTION_MANAGER":("COMPLETED",),
    "VALIDATION_PROMOTION":("BLOCKED",),
}


def run_acceptance():
    with TemporaryDirectory(prefix="titan-evolve-acceptance-") as tmp:
        root=Path(tmp)
        target=root/"src/nexus_titan/research/probe.py"
        target.parent.mkdir(parents=True)
        original=b"def probe(x):\n    return x\n"
        target.write_bytes(original)
        engine=TitanEvolveEngine(LearningStore(root/"learning.sqlite"))
        coordinator=EvolutionAgentCoordinator(engine,llm_enabled=False)
        candles=[]
        for i in range(180):
            p=100+((i%30) if i%60<30 else 30-(i%30))
            candles.append(dict(timestamp=f"2025-01-01T{9+i//60:02d}:{i%60:02d}:00+05:30",
                                open=float(p),high=float(p+1),low=float(p-1),
                                close=float(p),volume=1000.0))
        payload={
            "research_documents":[dict(title="Fabricated probe",text="Risk and fees affect research evidence.",source="synthetic:probe",topic="probe")],
            "learning_record":dict(topic="probe",content="Sample weakness.",source="synthetic:probe",evidence="Fabricated only.",confidence=0.2),
            "memory_query":"probe",
            "performance_metrics":dict(profit_factor=0.5,max_drawdown_pct=6.0,expectancy=-1.0,alpha_pct=-1.0,total_trades=2),
            "candles":candles,"baseline_strategy":"sma","candidate_strategy":"ema",
            "candidate_code":"def probe(x):\n    return x + 1\n",
            "candidate_path":"src/nexus_titan/research/probe.py",
            "skill_idea":dict(name="Review probe",instructions="Review evidence before promotion."),
            # Deliberately do not fabricate external test confirmation or approval.
        }
        outcomes=coordinator.run_cycle(payload,root)
        rows={o.agent_id:o for o in outcomes}
        status=engine.get_status()
        with engine.store._connect() as db:
            audited=db.execute("SELECT COUNT(*) FROM audit_log WHERE event='EVOLVE_AGENT_RUN'").fetchone()[0]
        expected_match=(len(outcomes)==len(EXPECTED) and set(rows)==set(EXPECTED)
                        and all(rows[k].status in v for k,v in EXPECTED.items()))
        evidence_match=False
        if expected_match:
            evidence_match=(
                bool(rows["KNOWLEDGE_DISCOVERY"].artifacts["learning_ids"])
                and rows["DEEP_RESEARCH"].artifacts["document_count"]==1
                and bool(rows["LEARNING_MEMORY"].artifacts["saved_learning_id"])
                and len(rows["SELF_ANALYSIS"].artifacts["issues"])>=4
                and bool(rows["INNOVATION"].artifacts["proposal_id"])
                and bool(rows["SELF_CODING"].artifacts["change_id"])
                and bool(rows["SKILL_DEVELOPMENT"].artifacts["proposal_id"])
                and rows["QUALITY_ASSURANCE"].artifacts["source_files_checked"]==1
                and rows["QUALITY_ASSURANCE"].artifacts["independent_test_execution_verified"] is False
                and rows["EVOLUTION_MANAGER"].artifacts["agents_completed_before_manager"]==10
                and audited==12 and status["active_skills"]==0
                and status["accepted_code_proposals"]==0 and status["pending_code_reviews"]==1
                and target.read_bytes()==original)
        return {
            "schema":"titan.evolve.specialist-offline-acceptance.v1",
            "status":"FIXED_SYNTHETIC_CYCLE_PASSED" if expected_match and evidence_match else "BLOCKED",
            "expected_specialists":12,"observed_specialists":len(outcomes),"audit_rows":audited,
            "specialists":[{"agent_id":o.agent_id,"status":o.status} for o in outcomes],
            "llm_enabled":False,"real_market_data_verified":False,
            "all_deployed_agents_verified":False,"owner_approval_authenticated":False,
            "strategy_promotion_authorized":False,"generated_code_executed":False,
            "live_trading_authorized":False,"broker_orders_transmitted":0,
        }


def main():
    try:
        result=run_acceptance()
    except (OSError,ValueError,TypeError,KeyError,RuntimeError):
        result={"status":"BLOCKED","live_trading_authorized":False,"broker_orders_transmitted":0}
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
    return 0 if result["status"]=="FIXED_SYNTHETIC_CYCLE_PASSED" else 2


if __name__=="__main__":
    raise SystemExit(main())
