import pytest
from scripts import research_worker_once as adapter

def test_session_adapter(tmp_path, monkeypatch):
    flags = dict(source="USER_SUPPLIED_UNVERIFIED", broker_orders_transmitted=0,
                 live_trading_authorized=False, paper_order_authorized=False,
                 weight_change_authorized=False, strategy_promotion_authorized=False,
                 operational_acceptance=False, independent_market_validation=False)
    report = {"session_review": dict(flags, schema="titan.agent-session-review.v1"),
              "cost_review": dict(flags, schema="titan.agent.cost-guard-review.v2"),
              "experiment": {"status": "INSUFFICIENT_SESSIONS", "strategy_promotion_authorized": False}}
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
