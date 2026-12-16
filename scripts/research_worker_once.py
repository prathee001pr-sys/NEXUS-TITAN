"""Trusted local research runner. Use --submit backtest --request-key ID with
--csv pointing at the contract CSV described by run_research_contract.py.
--due is an optional UTC epoch second. Invoke without --submit from a timer
to consume one due job. --watch polls every five seconds.
--read JOB retrieves verified persisted JSON. --checkpoint JOB replays a
pinned session review and writes only to a dedicated offline diagnostic
store next to the queue. No automatic learning or promotion."""
import argparse
import json
import os
import subprocess
import sys
import time
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from nexus_titan.research_job_queue import ResearchQueue
from nexus_titan.research_job_worker import ResearchWorker, enforce_research
from nexus_titan.research_report_store import ResearchReportStore

def _run_report(path, script, max_bytes):
    with tempfile.TemporaryDirectory(prefix="titan-research-") as directory:
        output = Path(directory) / "report.json"
        if script not in ("run_agent_evaluation_v2.py", "run_agent_session_review.py",
                          "run_research_contract.py", "run_contract_batch.py", "run_fo_walkforward.py", "review_research_archive.py"):
            raise ValueError("Unknown research script")
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / script),
             "--csv", str(path.resolve()), "--output", str(output)],
            cwd=ROOT, env={"PYTHONPATH": str(ROOT / "src") + ":" + str(ROOT)}, timeout=240, check=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if output.stat().st_size > max_bytes:
            raise ValueError("Report exceeds storage limit")
        report = json.loads(output.read_text(encoding="utf-8"))
        enforce_research(report)
        if report.get("source_sha256") != ResearchWorker._digest(path):
            raise ValueError("Unexpected report source")
        return report

def evaluate(path, max_bytes=16 * 1024 * 1024):
    report = _run_report(path, "run_agent_evaluation_v2.py", max_bytes)
    if report.get("schema") != "titan.agent-evaluation.offline.v2":
        raise ValueError("Unexpected report schema")
    for flag in ("paper_order_authorized", "live_trading_authorized",
                 "weight_change_authorized", "strategy_promotion_authorized"):
        if report.get(flag) is not False:
            raise ValueError("Research boundary violation")
    if report.get("broker_orders_transmitted") != 0:
        raise ValueError("Unexpected order transmission")
    return report

def session_review(path, max_bytes=16 * 1024 * 1024):
    report = _run_report(path, "run_agent_session_review.py", max_bytes)
    if not isinstance(report, dict) or not all(isinstance(report.get(key), dict)
            for key in ("session_review", "cost_review", "experiment")):
        raise ValueError("Unexpected session report")
    enforce_research(report)
    for name, schema in (("session_review", "titan.agent-session-review.v1"),
                         ("cost_review", "titan.agent.cost-guard-review.v2")):
        part = report[name]
        if (part.get("schema") != schema or part.get("source") != "USER_SUPPLIED_UNVERIFIED"
                or part.get("broker_orders_transmitted") != 0
                or any(part.get(k) is not False for k in (
                    "paper_order_authorized", "live_trading_authorized", "weight_change_authorized",
                    "strategy_promotion_authorized", "operational_acceptance", "independent_market_validation"))):
            raise ValueError("Unexpected session evidence")
    if report["experiment"].get("status") not in (
            "INSUFFICIENT_SESSIONS", "NO_TEST_OPPORTUNITIES", "EVALUATED"):
        raise ValueError("Unexpected experiment")
    return report

def backtest(path, max_bytes=16 * 1024 * 1024):
    report = _run_report(path, "run_research_contract.py", max_bytes)
    if (report.get("schema") != "titan.fo.contract-job.v1"
            or report.get("research_only") is not True
            or report.get("real_market_data_verified") is not False
            or report.get("broker_orders_transmitted") != 0
            or any(report.get(k) is not False for k in (
                "strategy_promotion_authorized", "weight_change_authorized",
                "live_trading_authorized", "paper_order_authorized"))
            or len(report["scores"]) != 8
            or any(set(v) != {"base", "stress"} for v in report["scores"].values())):
        raise ValueError("Invalid contract research report")
    return report


def contract_batch(path, max_bytes=16 * 1024 * 1024):
    report = _run_report(path, "run_contract_batch.py", max_bytes)
    if (report.get("schema") != "titan.fo.contract-batch.v1"
            or report.get("research_only") is not True
            or report.get("real_market_data_verified") is not False
            or report.get("broker_orders_transmitted") != 0
            or any(report.get(key) is not False for key in (
                "live_trading_authorized", "paper_order_authorized",
                "weight_change_authorized", "strategy_promotion_authorized"))
            or not 1 <= len(report["trials"]) <= 64
            or len(report["summary"]) != 8
            or report["bars"] != sum(t["bars"] for t in report["trials"])):
        raise ValueError("Invalid batch evidence")
    from scripts.run_contract_batch import summarize
    if report["summary"] != summarize(report["trials"]):
        raise ValueError("Batch totals do not reconcile")
    return report


def archive_review(path, max_bytes=16 * 1024 * 1024):
    report = _run_report(path, "review_research_archive.py", max_bytes)
    if (report.get("schema") != "titan.spot.archive-review.v1"
            or report.get("derivatives_verified") is not False
            or report.get("source") != "EXPLORATORY_SPOT_PROXY"):
        raise ValueError("Unexpected archive review")
    return report


def walkforward(path, max_bytes=16 * 1024 * 1024):
    from scripts.run_fo_walkforward import SCHEMA, walk
    report = _run_report(path, "run_fo_walkforward.py", max_bytes)
    if (report.get("schema") != SCHEMA or report.get("research_only") is not True
            or report.get("real_market_data_verified") is not False
            or report.get("broker_orders_transmitted") != 0
            or any(report.get(k) is not False for k in ("live_trading_authorized",
                "paper_order_authorized","weight_change_authorized","strategy_promotion_authorized"))
            or report["analysis"] != walk(report["trials"])):
        raise ValueError("Invalid walk-forward evidence")
    return report


HANDLERS = {"fo_walkforward": walkforward, "archive_review": archive_review, "contract_batch": contract_batch, "backtest": backtest, "agent_evaluation": evaluate, "session_review": session_review}


def checkpoint(worker, job_id, path):
    """Only persist reproduced session diagnostics in an isolated sidecar."""
    status = worker.queue.status(job_id)
    if (not status or status["kind"] != "session_review" or not status["pin"]
            or status["pin"] != worker._digest(path)):
        raise ValueError("Expected a pinned session review")
    original = worker.report_for(job_id)
    if original["experiment"].get("status") != "EVALUATED":
        raise ValueError("Insufficient research evidence")
    replay = session_review(path)
    if replay != original or replay["source_sha256"] != status["pin"]:
        raise ValueError("Replay mismatch")
    from nexus_titan.self_improvement.engine import LearningStore
    db = Path(worker.queue.path + ".diagnostics.sqlite")
    if db.is_symlink() or (db.exists() and (db.samefile(path) or db.stat().st_nlink != 1)):
        raise ValueError("Invalid diagnostics path")
    return LearningStore(db).checkpoint_session_experiment(replay["experiment"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--dataset-id")
    parser.add_argument("--csv", "--input", type=Path, help="Contract CSV, agent CSV or v4 results ZIP")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--submit", choices=HANDLERS)
    mode.add_argument("--read")
    mode.add_argument("--watch", action="store_true")
    mode.add_argument("--checkpoint")
    mode.add_argument("--status")
    mode.add_argument("--cancel")
    parser.add_argument("--request-key")
    parser.add_argument("--due", type=int, default=0)
    args = parser.parse_args()
    if not args.submit and (args.request_key or args.due):
        parser.error("Scheduling flags require --submit")
    if args.csv:
        for suffix in ("", ".diagnostics.sqlite"):
            for trailer in ("", "-wal", "-shm", "-journal"):
                reserved = Path(str(args.queue) + suffix + trailer)
                if (args.csv.resolve() == reserved.resolve()
                        or args.csv.exists() and reserved.exists() and reserved.samefile(args.csv)):
                    parser.error("Database paths cannot be inputs")
    queue = ResearchQueue(args.queue)
    store = ResearchReportStore(args.report_dir)
    if args.checkpoint:
        if not args.csv or args.csv.is_symlink() or not args.csv.is_file():
            parser.error("Supply the original CSV for replay")
        result = checkpoint(ResearchWorker(queue, {}, {}, store), args.checkpoint, args.csv)
    elif args.read:
        result = ResearchWorker(queue, {}, {}, store).report_for(args.read)
    elif args.status:
        result = queue.status(args.status)
    elif args.cancel:
        result = {"cancelled": queue.cancel(args.cancel)}
    else:
        if not args.dataset_id or not args.csv or args.csv.is_symlink() or not args.csv.is_file():
            parser.error("Provide a dataset ID and regular CSV")
        if args.submit:
            if not args.request_key:
                parser.error("Submission requires a request key")
            pin = ResearchWorker._digest(args.csv)
            job = queue.submit(args.submit, args.dataset_id, args.request_key,
                               pin=pin, due=args.due, retry_limit=1)
            result = queue.status(job)
        else:
            worker = ResearchWorker(queue, {args.dataset_id: args.csv}, HANDLERS, store)
            if args.watch:
                while True:
                    receipt = worker.run_once(matching_only=True)
                    if receipt:
                        receipt["state"] = queue.status(receipt["id"])["state"]
                        print(json.dumps(receipt), flush=True)
                    else:
                        time.sleep(5)
            result = worker.run_once(matching_only=True)
            if result:
                result["state"] = queue.status(result["id"])["state"]
                if not result["result_committed"] or result["state"] != "succeeded":
                    print(json.dumps(result))
                    return 1
    print(json.dumps(result, allow_nan=False))
    return 0 if result is not None or not args.status else 1


if __name__ == "__main__":
    os.umask(0o077)
    raise SystemExit(main())
