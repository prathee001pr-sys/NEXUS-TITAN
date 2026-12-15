import pytest
from nexus_titan.research_job_queue import ResearchQueue

def test_persistence_and_idempotency(tmp_path):
    path = tmp_path / "jobs.db"
    q = ResearchQueue(path)
    job = q.submit("backtest", "nifty", "request1")
    q = ResearchQueue(path)
    assert q.submit("backtest", "nifty", "request1") == job
    with pytest.raises(ValueError):
        q.submit("agent_evaluation", "nifty", "request1")
    claim = q.claim()
    assert claim["id"] == job
    assert q.claim() is None
    assert not q.finish(job, "wrong", {}, success=True)
    assert q.finish(job, claim["lease"], {"report": "abc"}, success=True)
    assert not q.finish(job, claim["lease"], {}, success=True)
    status = q.status(job)
    assert status["state"] == "succeeded"
    assert status["result"] == {"report": "abc"}
    assert status["live_trading_authorized"] is False
    assert status["paper_order_authorized"] is False

def test_cancel_and_invalid_requests(tmp_path):
    q = ResearchQueue(tmp_path / "jobs.db")
    for kind, dataset in [("live", "nifty"), ("backtest", "../secret")]:
        with pytest.raises(ValueError):
            q.submit(kind, dataset, "request1")
    job = q.submit("session_review", "nifty", "request2")
    assert q.cancel(job)
    assert not q.cancel(job)
    assert q.claim() is None
    assert q.status(job)["state"] == "cancelled"

def test_expired_lease(tmp_path, monkeypatch):
    import nexus_titan.research_job_queue as module
    monkeypatch.setattr(module.time, "time", lambda: 100)
    q = ResearchQueue(tmp_path / "jobs.db")
    job = q.submit("backtest", "nifty", "request1")
    claim = q.claim(1)
    monkeypatch.setattr(module.time, "time", lambda: 102)
    assert not q.finish(job, claim["lease"], {}, success=True)
    assert q.claim() is None
    assert q.status(job)["state"] == "failed"
