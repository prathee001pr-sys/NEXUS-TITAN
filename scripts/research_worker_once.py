"""Run one queued offline agent evaluation using a trusted local registry."""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from nexus_titan.research_job_queue import ResearchQueue
from nexus_titan.research_job_worker import ResearchWorker
from nexus_titan.research_report_store import ResearchReportStore

def _run_report(path, script, max_bytes):
    with tempfile.TemporaryDirectory(prefix="titan-research-") as directory:
        output = Path(directory) / "report.json"
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / script),
             "--csv", str(path), "--output", str(output)],
            cwd=ROOT, timeout=240, check=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if output.stat().st_size > max_bytes:
            raise ValueError("Report exceeds storage limit")
        return json.loads(output.read_text(encoding="utf-8"))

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
    def verify(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ("paper_order_authorized", "live_trading_authorized",
                           "weight_change_authorized", "strategy_promotion_authorized") and item is not False:
                    raise ValueError("Research boundary violation")
                if key == "broker_orders_transmitted" and item != 0:
                    raise ValueError("Unexpected order transmission")
                verify(item)
        elif isinstance(value, list):
            for item in value:
                verify(item)
    verify(report)
    return report

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    args = parser.parse_args()
    worker = ResearchWorker(ResearchQueue(args.queue),
                            {args.dataset_id: args.csv},
                            {"agent_evaluation": evaluate, "session_review": session_review},
                            report_store=ResearchReportStore(args.report_dir))
    print(json.dumps(worker.run_once(lease_seconds=300)))

if __name__ == "__main__":
    main()
