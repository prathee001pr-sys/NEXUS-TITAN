import pytest
from scripts import research_worker_once as adapter

def test_session_adapter(tmp_path, monkeypatch):
    report = {"session_review": {}, "cost_review": {},
              "experiment": {"strategy_promotion_authorized": False}}
    def run(path, script, max_bytes):
        assert script == "run_agent_session_review.py"
        assert max_bytes == 16 * 1024 * 1024
        return report
    monkeypatch.setattr(adapter, "_run_report", run)
    assert adapter.session_review(tmp_path / "data.csv") == report
    report["experiment"]["nested"] = [{"live_trading_authorized": True}]
    with pytest.raises(ValueError, match="boundary"):
        adapter.session_review(tmp_path / "data.csv")
    report["experiment"]["nested"] = [{"broker_orders_transmitted": 1}]
    with pytest.raises(ValueError, match="transmission"):
        adapter.session_review(tmp_path / "data.csv")
    del report["cost_review"]
    with pytest.raises(ValueError, match="Unexpected"):
        adapter.session_review(tmp_path / "data.csv")
