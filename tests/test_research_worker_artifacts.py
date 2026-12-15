from nexus_titan.research_job_queue import ResearchQueue
from nexus_titan.research_job_worker import ResearchWorker
from nexus_titan.research_report_store import ResearchReportStore

def test_large_worker_report(tmp_path):
    data = tmp_path / "data.csv"
    data.write_text("close\n100\n")
    queue = ResearchQueue(tmp_path / "queue.db")
    store = ResearchReportStore(tmp_path / "reports")
    report = {"rows": list(range(30000))}
    job = queue.submit("agent_evaluation", "nifty", "r1")
    worker = ResearchWorker(queue, {"nifty": data},
                            {"agent_evaluation": lambda p: report},
                            report_store=store)
    assert worker.run_once()["result_committed"]
    status = queue.status(job)
    assert status["state"] == "succeeded"
    result = status["result"]
    assert "report" not in result
    assert result["report_sha256"] == result["report_ref"]["sha256"]
    assert store.get(result["report_sha256"]) == report
