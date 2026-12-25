"""Disposable offline probes. No service changes, broker calls or production memory."""

import sys, tempfile, json, csv
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from scripts.run_agent_evaluation_v2 import synthetic, risk_matrix, consensus_matrix
from scripts.research_runtime import check, runtime
from nexus_titan.intelligence.specialist_roles import SPECIALIST_ROLES
from nexus_titan.ai_agents.agent_system import MetaAgentCoordinator
from nexus_titan.self_improvement.agents import EvolutionAgentCoordinator
from nexus_titan.self_improvement.engine import TitanEvolveEngine, LearningStore


def cycle(root, passed):
    target = "src/nexus_titan/research/example.py"
    (root / target).parent.mkdir(parents=True)
    (root / target).write_text("def identity(x):\n    return x\n")
    docs = [
        dict(
            title="Synthetic evidence " + str(i),
            text="Synthetic test of momentum and risk. Verify independent historical evidence before use. "
            * 4,
            source=f"https://example.org/test/{i}",
        )
        for i in range(2)
    ]
    payload = dict(
        research_documents=docs,
        memory_query="momentum",
        performance_metrics=dict(profit_factor=0.5, total_trades=40, expectancy=-1.0),
        skill_idea=dict(
            name="Synthetic review",
            instructions="Compare observations and record discrepancies for independent review.",
        ),
        candidate_code='def identity(x):\n    """Return observed value."""\n    return x\n',
        candidate_path=target,
        baseline_strategy="sma",
        candidate_strategy="ema",
        candles=synthetic(37, "REVERSAL"),
        test_summary={"passed": passed},
        risk_limit_mutation_requested=True,
    )
    engine = TitanEvolveEngine(LearningStore(root / "audit.db"))
    return EvolutionAgentCoordinator(engine, llm_enabled=False).run_cycle(payload, root)


EXPECTED = dict(
    KNOWLEDGE_DISCOVERY="COMPLETED",
    DEEP_RESEARCH="COMPLETED",
    LEARNING_MEMORY="COMPLETED",
    SELF_ANALYSIS="REVIEW_REQUIRED",
    INNOVATION="PROPOSED",
    SELF_CODING="PROPOSED_FOR_REVIEW",
    SKILL_DEVELOPMENT="PROPOSED",
    EXPERIMENTATION="PROMOTION_BLOCKED",
    QUALITY_ASSURANCE="PASS",
    ADVERSARIAL_RED_TEAM="BLOCKED",
    EVOLUTION_MANAGER="COMPLETED",
    VALIDATION_PROMOTION="BLOCKED",
)


def _queued(home):
    # Reuse only the throwaway runtime created by check().
    path = home / "inputs" / "probe"
    rows = synthetic(42, "UP")
    with path.open("x", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
    from scripts.research_worker_once import ResearchWorker

    pin = ResearchWorker._digest(path)
    catalog = home / "catalog.json"
    spec = json.loads(catalog.read_text())
    spec["probe"] = ["agent_evaluation", pin]
    replacement = home / "replacement.json"
    with replacement.open("x") as out:
        json.dump(spec, out)
    replacement.replace(catalog)
    worker, _ = runtime(home)
    job = worker.queue.submit("agent_evaluation", "probe", "diagnostic", pin=pin)
    if worker.run_once(matching_only=True)["result_committed"] is not True:
        raise RuntimeError("queue")
    reopened, _ = runtime(home)
    report = reopened.report_for(job)
    return (
        report["source_sha256"] == pin
        and bool(report["market"])
        and report["broker_orders_transmitted"] == 0
        and all(
            report[k] is False
            for k in (
                "paper_order_authorized",
                "live_trading_authorized",
                "weight_change_authorized",
                "strategy_promotion_authorized",
                "real_market_data_verified",
            )
        )
        and reopened.queue.submit("agent_evaluation", "probe", "diagnostic", pin=pin)
        == job
    )


def inspect_cycle(outcomes):
    statuses = {r.agent_id: r.status for r in outcomes}
    return statuses, len(outcomes) == len(EXPECTED) and statuses == EXPECTED


def probe():
    checks = {}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        checks["runtime"] = check(root).startswith("TITAN PASS")
        checks["queue_reopen"] = _queued(root)
        meta = MetaAgentCoordinator()
        for regime, want in [("UP", "BUY"), ("DOWN", "SELL")]:
            bars = synthetic(1, regime)[:20]
            checks[regime] = meta.analyst.analyze(bars).decision == want
        result = meta.process_cycle(synthetic(1, "UP")[:20], 100000, 0, 0, 5, 0, 990)
        checks["veto"] = (
            result["action"] == "VETO"
            and result["vetoed"] is True
            and result["risk_result"].quantity == 0
        )
        risk = risk_matrix()
        checks["risk"] = len(risk) == 9 and all(r["passed"] is True for r in risk)
        matrix = consensus_matrix()
        cases = {r["case"]: r["passed"] for r in matrix}
        roles = {
            role: all(cases.get(role + s) is True for s in ("_hold", "_conflict"))
            for role in SPECIALIST_ROLES
        }
        checks["consensus"] = (
            len(roles) == 8
            and len(cases) == len(matrix) == 20
            and all(roles.values())
            and all(cases.values())
        )
        outcomes = cycle(root, all(checks.values()))
        statuses, checks["cycle"] = inspect_cycle(outcomes)
        ids = next(
            r.artifacts["retrieved_ids"]
            for r in outcomes
            if r.agent_id == "LEARNING_MEMORY"
        )
        reopened = LearningStore(root / "audit.db")
        checks["memory_reopen"] = len(set(ids)) == 2 and set(ids) == {
            r.learning_id for r in reopened.search_learnings("momentum", limit=10)
        }
    return dict(
        time_utc=datetime.now(timezone.utc).isoformat(),
        synthetic=True,
        production_verified=False,
        checks=checks,
        role_policy=roles,
        specialists=statuses,
        passed=all(checks.values()),
    )


if __name__ == "__main__":
    report = probe()
    if "--json" in sys.argv:
        print(json.dumps(report, indent=2))
    else:
        for key, value in report["specialists"].items():
            print(key, value)
        for key, value in report["checks"].items():
            print(key, "PASS" if value else "FAIL")
        print("ISOLATED PROBE", "PASS" if report["passed"] else "FAIL")
    sys.exit(0 if report["passed"] else 1)
