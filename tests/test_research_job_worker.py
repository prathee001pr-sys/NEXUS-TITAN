from nexus_titan.research_job_queue import ResearchQueue
from nexus_titan.research_job_worker import ResearchWorker

def test_worker_report(tmp_path):
    path = tmp_path / "data.csv"
    path.write_text("close\n100\n")
    queue = ResearchQueue(tmp_path / "jobs.db")
    job = queue.submit("backtest", "nifty", "r1")
    worker = ResearchWorker(queue, {"nifty": path}, {"backtest": lambda p: {"rows": len(p.read_text().splitlines()) - 1}})
    assert worker.run_once()["result_committed"]
    status = queue.status(job)
    assert status["state"] == "succeeded"
    assert status["result"]["report"] == {"rows": 1}
    assert len(status["result"]["report_sha256"]) == 64
    assert worker.run_once() is None

def test_worker_rejects_changed_dataset(tmp_path):
    path = tmp_path / "data.csv"
    path.write_text("before")
    queue = ResearchQueue(tmp_path / "jobs.db")
    job = queue.submit("backtest", "nifty", "r1")
    def mutate(p):
        p.write_text("after")
        return {}
    worker = ResearchWorker(queue, {"nifty": path}, {"backtest": mutate})
    assert worker.run_once()["result_committed"]
    assert queue.status(job)["state"] == "failed"

def test_worker_unknown_dataset(tmp_path):
    queue = ResearchQueue(tmp_path / "jobs.db")
    job = queue.submit("agent_evaluation", "unknown", "r1")
    worker = ResearchWorker(queue, {}, {})
    assert worker.run_once()["result_committed"]
    assert queue.status(job)["result"] == {"error": "RESEARCH_JOB_FAILED"}
