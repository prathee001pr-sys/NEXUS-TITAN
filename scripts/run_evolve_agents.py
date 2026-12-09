"""Run TITAN EVOLVE's supervised local specialist cycle.

This runner does not enable live trading, execute generated code, or automatically
promote skills. Configure LLM access explicitly through environment secrets only
when model-assisted research is intended.
"""
from __future__ import annotations

import argparse
import json
import sys
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nexus_titan.research.backtest import load_candles, run_backtest
from nexus_titan.research.v6_strategies import AVAILABLE_STRATEGIES
from nexus_titan.self_improvement import (
    LearningStore, ResearchDocument, TitanEvolveEngine, EvolutionAgentCoordinator,
)
from nexus_titan.self_improvement.agents import ExperimentationAgent, fo_research_operations


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in offline plan")
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError("Non-finite JSON constant in offline plan")


def _read_plan(path: Path) -> dict:
    with path.open("rb") as stream:
        content = stream.read(65_537)
    if len(content) > 65_536:
        raise ValueError("Offline plan exceeds 64 KiB")
    plan = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_object,
                      parse_constant=_reject_constant)
    if type(plan) is not dict:
        raise ValueError("Offline plan must be a JSON object")
    return plan


def _read_fo_plan(path: Path) -> dict:
    plan = _read_plan(path)
    if (type(plan) is not dict or len(plan) != 1 or not fo_research_operations(plan)
            or not isinstance(next(iter(plan.values())), dict)):
        raise ValueError("Expected one F&O operation with an object of settings")
    return plan


def main() -> int:
    parser = argparse.ArgumentParser(description="NEXUS TITAN EVOLVE supervised agent cycle")
    parser.add_argument("--csv", type=Path, help="Local OHLCV data for self-analysis or an F&O research plan")
    parser.add_argument("--fo-research-plan", type=Path,
                        help="Offline JSON settings for research_campaign, parameter_evolution, strategy_discovery, freeze_holdout, frozen_holdout or decision_alternatives")
    parser.add_argument("--review-plan", type=Path, help="Isolated local review JSON; no model calls or agent cycle")
    parser.add_argument("--db", default=str(ROOT / "data" / "titan_evolve_runtime.db"))
    parser.add_argument("--decision-source-id", help="Read one archived counterfactual source and its review")
    parser.add_argument("--capital", type=float, help="Self-analysis capital (default 50000)")
    parser.add_argument("--strategy", choices=sorted(AVAILABLE_STRATEGIES),
                        help="Self-analysis strategy (default ema)")
    parser.add_argument("--llm-disabled", action="store_true",
                        help="Force deterministic local specialists even when LLM secrets are configured.")
    parser.add_argument("--json-out", default=None)
    args = parser.parse_args()
    if args.decision_source_id is not None:
        if any(v is not None for v in (args.csv, args.capital, args.strategy, args.fo_research_plan, args.review_plan, args.json_out)):
            parser.error("--decision-source-id accepts only a local database")
        try:
            store = LearningStore(args.db, read_only=True)
            coordinator = EvolutionAgentCoordinator(TitanEvolveEngine(store), llm_enabled=False)
            report = coordinator.run_improvement_review({"operation": "decision_lineage",
                                                        "source_id": args.decision_source_id})
            print(json.dumps(report, sort_keys=True, allow_nan=False))
            return 0
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            print("Archived decision review unavailable or inconsistent.", file=sys.stderr)
            return 2
    if args.fo_research_plan and (args.csv is None or args.capital is not None or args.strategy is not None):
        parser.error("--fo-research-plan requires --csv; supply research settings in the plan")

    if args.review_plan and (args.fo_research_plan or args.csv or args.capital is not None or args.strategy is not None):
        parser.error("--review-plan cannot be combined with research or cycle inputs")
    try:
        if args.json_out:
            output = Path(args.json_out).resolve()
            db_path = Path(args.db).resolve()
            protected = [db_path, *(Path(str(db_path) + suffix) for suffix in ("-wal", "-shm", "-journal"))]
            protected.extend(p.resolve() for p in (args.csv, args.fo_research_plan, args.review_plan) if p is not None)
            if output in protected or (output.exists() and any(p.exists() and output.samefile(p) for p in protected)):
                raise ValueError("Report output must not overwrite or alias a database or input file")
        if args.review_plan:
            request = _read_plan(args.review_plan)
            operation = EvolutionAgentCoordinator.validate_improvement_review(request)
            # A review is not database provisioning. Preflight an existing archive
            # without creating tables or changing its journal mode on rejection.
            store = LearningStore(args.db, read_only=True)
            if operation in ("checkpoint", "evaluate"):
                with store._connect() as db:
                    db.execute("SELECT audit_id, details_json FROM audit_log LIMIT 0")
                    db.execute("SELECT learning_id, topic, content FROM learnings LIMIT 0")
                if operation == "evaluate":
                    record = store.get_learning(request["learning_id"])
                    if record is None or record.topic != "evolve-specialist-review-task":
                        raise ValueError("Archived specialist review task missing")
                store = LearningStore(store.db_path)
            coordinator = EvolutionAgentCoordinator(TitanEvolveEngine(store), llm_enabled=False)
            report = coordinator.run_improvement_review(request)
            rendered = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
            if args.json_out:
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
            print(rendered)
            return 0
        payload = {"memory_query": "backtest", "research_documents": []}
        if args.fo_research_plan:
            payload = _read_fo_plan(args.fo_research_plan)
            try:
                payload["candles"] = load_candles(args.csv)
            except ValueError:
                raise ValueError("F&O input did not pass canonical candle validation") from None
        elif args.csv:
            candles = load_candles(args.csv)
            strategy = AVAILABLE_STRATEGIES[args.strategy or "ema"]()
            backtest = run_backtest(
                candles, starting_capital=50_000.0 if args.capital is None else args.capital,
                signal=strategy.get_signal,
                fee_per_side=20.0, slippage_per_side=2.0,
            )
            payload.update({
                "candles": candles,
                "performance_metrics": {
                    "profit_factor": backtest.profit_factor,
                    "max_drawdown_pct": backtest.max_drawdown_percent,
                    "expectancy": backtest.expectancy,
                    "alpha_pct": backtest.alpha_percent,
                    "total_trades": backtest.total_trades,
                },
                "learning_record": {
                    "topic": "sample-backtest-observation",
                    "content": f"{strategy.name}: {backtest.return_percent:.3f}% on supplied sample.",
                    "source": Path(args.csv).name,
                    "evidence": "Exploratory sample only; not verified market history.",
                    "confidence": 0.30,
                    "tags": ["historical", "exploratory"],
                },
                "research_documents": [ResearchDocument(
                    title="Backtest provenance",
                    text=f"Supplied CSV contains {len(candles)} rows. Its external provenance/licence is not verified.",
                    source=f"local-csv:{Path(args.csv).name}", topic="data-quality",
                )],
            })
        engine = TitanEvolveEngine(LearningStore(Path(args.db).resolve()))
        coordinator = EvolutionAgentCoordinator(engine, llm_enabled=not (args.llm_disabled or args.fo_research_plan))
        outcomes = coordinator.run_cycle(payload, ROOT)
        report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "agent_count": len(outcomes),
            "agent_results": [
                {"agent_id": item.agent_id, "status": item.status, "summary": item.summary,
                 "evidence": list(item.evidence), "artifacts": dict(item.artifacts),
                 "duration_ms": item.duration_ms}
                for item in outcomes
            ],
            "storage": engine.get_status(),
            "safety": {"live_trading_enabled": False, "generated_code_executed": False,
                       "production_changes_applied": False, "promotion_requires_human_approval": True},
        }
        rendered = json.dumps(report, indent=2, ensure_ascii=False, default=str)
        print(rendered)
        if args.json_out:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(rendered + "\n", encoding="utf-8")
        if args.fo_research_plan and not any(
            item.agent_id == ExperimentationAgent.agent_id and item.status == "RESEARCH_ONLY" for item in outcomes
        ):
            return 2
        return 0 if all(item.status != "ERROR" for item in outcomes) else 2
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        details = f": {exc}" if not args.fo_research_plan or isinstance(exc, ValueError) else ""
        print(f"EVOLVE cycle rejected or failed: {type(exc).__name__}{details}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
