import json
import pytest
from scripts import research_worker_once as adapter

def test_adapter(tmp_path, monkeypatch):
    csv = tmp_path / "data.csv"
    csv.write_text("close\n100\n")
    report = dict(source_sha256=adapter.ResearchWorker._digest(csv), schema="titan.agent-evaluation.offline.v2",
                  paper_order_authorized=False, live_trading_authorized=False,
                  weight_change_authorized=False, strategy_promotion_authorized=False,
                  broker_orders_transmitted=0)
    def run(argv, **kwargs):
        assert kwargs["timeout"] == 240
        assert kwargs["check"] is True
        assert argv[argv.index("--csv") + 1] == str(csv)
        from pathlib import Path
        Path(argv[argv.index("--output") + 1]).write_text(json.dumps(report))
    monkeypatch.setattr(adapter.subprocess, "run", run)
    assert adapter.evaluate(csv) == report
    report["live_trading_authorized"] = True
    with pytest.raises(ValueError, match="boundary"):
        adapter.evaluate(csv)
    report["live_trading_authorized"] = False
    report["broker_orders_transmitted"] = 1
    with pytest.raises(ValueError, match="transmission"):
        adapter.evaluate(csv)
