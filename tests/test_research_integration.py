"""Synthetic CSV fixtures exercise the real local engine, with no market claims."""
import json
import math
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from scripts import research_worker_once as runner
from scripts.run_research_contract import evaluate
from nexus_titan.research_job_queue import ResearchQueue
from nexus_titan.research_job_worker import ResearchWorker
from nexus_titan.research_report_store import ResearchReportStore


def fixture(path, side="CE"):
    lines = ["timestamp,open,high,low,close,volume,underlying,expiry,side,strike,"
             "lot_size,capital,spread_bps,slippage_per_side"]
    for i in range(150):
        stamp = datetime(2026, 6, 2, 9, 15) + timedelta(minutes=i)
        strike = 0 if side == "FUT" else 22000
        price = (22000 if not strike else 100) + 8 * math.sin(i / 5)
        lines.append(f"{stamp.isoformat()},{price},{price+1},{price-1},{price},100000,"
                     f"NIFTY,2026-06-30,{side},{strike},10,3000000,2,0.05")
    path.write_text("\n".join(lines))
    return path


@pytest.mark.parametrize("side", ["CE", "PE", "FUT"])
def test_real_engine_cli(tmp_path, side):
    data = fixture(tmp_path / "bars.csv", side)
    args = [sys.executable, str(Path(runner.__file__).resolve()), "--queue", str(tmp_path/"q"),
            "--report-dir", str(tmp_path/"reports")]
    inputs = ["--dataset-id", "fixture", "--csv", str(data)]

    def call(*extra):
        return json.loads(subprocess.check_output(args + list(extra), cwd=tmp_path))

    submit = inputs + ["--submit", "backtest", "--request-key", "fixture01"]
    job = call(*submit)["id"]
    assert call(*submit)["id"] == job
    assert call(*inputs)["state"] == "succeeded"
    report = call("--read", job)
    assert report["source_sha256"] == ResearchWorker._digest(data)
    assert report["contract"]["side"] == side and report["bars"] == 150
    assert len(report["scores"]) == 8 and report["broker_orders_transmitted"] == 0
    assert report["live_trading_authorized"] is report["paper_order_authorized"] is False
    sma = report["scores"]["sma"]
    assert sma["base"]["total_trades"] > 0 and sma["base"]["total_fees"] > 0
    assert sma["stress"]["net_profit"] != sma["base"]["net_profit"]
    assert call(*inputs) is None


@pytest.mark.parametrize("old,new", [("09:16", "09:17"), ("NIFTY", "BANKNIFTY"),
                                     ("2026-06-30", "2026-05-30"), ("100000,", "0,")])
def test_reject_bad_contract(tmp_path, old, new):
    data = fixture(tmp_path / "bars.csv")
    data.write_text(data.read_text().replace(old, new, 1))
    with pytest.raises(ValueError):
        evaluate(data)


def test_schedule_and_crash_fencing(tmp_path, monkeypatch):
    import nexus_titan.research_job_queue as module
    now = 100
    monkeypatch.setattr(module.time, "time", lambda: now)
    q = ResearchQueue(tmp_path / "jobs")
    other = q.submit("backtest", "other", "first")
    job = q.submit("backtest", "target", "second", due=110, pin="a"*64, retry_limit=1)
    assert not q.claim(datasets=["target"])
    now = 110
    first = q.claim(1, datasets=["target"])
    now += 2
    second = ResearchQueue(q.path).claim(1, datasets=["target"])
    assert first["id"] == second["id"] == job
    assert not q.finish(job, first["lease"], {}, success=True)
    now += 2
    assert not q.claim(datasets=["target"])
    assert q.status(job)["state"] == "failed" and q.status(job)["attempts"] == 2
    assert q.status(other)["state"] == "queued"


def test_concurrent_claim_and_pin(tmp_path):
    q = ResearchQueue(tmp_path / "q")
    with ThreadPoolExecutor(6) as pool:
        ids = set(pool.map(lambda _: q.submit("backtest", "a", "same"), range(12)))
        assert len(ids) == 1
        assert sum(bool(v) for v in pool.map(lambda _: q.claim(), range(12))) == 1
    data = fixture(tmp_path/"data.csv")
    job = q.submit("backtest", "a", "changed", pin=ResearchWorker._digest(data))
    data.write_text("different")
    worker = ResearchWorker(q, {"a": data}, {"backtest": lambda p: pytest.fail("changed")})
    worker.run_once()
    assert q.status(job)["state"] == "failed"


def test_concurrent_quota(tmp_path):
    def put(i):
        try:
            return ResearchReportStore(tmp_path, total_bytes=7).put({"k": i})
        except ValueError as exc:
            assert "quota" in str(exc)
            return None

    with ThreadPoolExecutor(4) as pool:
        refs = list(pool.map(put, range(4)))
    assert sum(bool(r) for r in refs) == 1
    winner = next(i for i, r in enumerate(refs) if r)
    assert put(winner) == refs[winner]


def test_low_capital_futures_rejection(tmp_path):
    data = fixture(tmp_path/"contract.csv", "FUT")
    data.write_text(data.read_text().replace(",3000000,", ",1000000,"))
    result = evaluate(data)["scores"]["sma"]["base"]
    assert result["total_trades"] == 0
    assert result["rejected_for_risk_count"] > 0


def test_report_not_available_after_corruption(tmp_path):
    data = fixture(tmp_path/"contract.csv")
    q = ResearchQueue(tmp_path/"q")
    store = ResearchReportStore(tmp_path/"store")
    worker = ResearchWorker(q, {"a": data}, {"backtest": evaluate}, store)
    job = q.submit("backtest", "a", "x", pin=ResearchWorker._digest(data))
    with pytest.raises(ValueError):
        worker.report_for(job)
    worker.run_once()
    ref = q.status(job)["result"]["report_sha256"]
    (store.root / (ref + ".json")).write_text("{}")
    with pytest.raises(ValueError, match="integrity"):
        worker.report_for(job)


@pytest.mark.parametrize("kind", ["session_review", "agent_evaluation"])
def test_existing_adapters(tmp_path, kind):
    data = fixture(tmp_path / "a.csv")
    rows = [line.split(",")[:6] for line in data.read_text().splitlines()]
    for row in rows[1:]:
        row[0] += "+05:30"
    data.write_text("\n".join(",".join(row) for row in rows))
    q = ResearchQueue(tmp_path / "jobs")
    pin = ResearchWorker._digest(data)
    job = q.submit(kind, "fixture", "sample", pin=pin)
    worker = ResearchWorker(q, {"fixture": data}, runner.HANDLERS, ResearchReportStore(tmp_path / "reports"))
    worker.run_once(matching_only=True)
    report = worker.report_for(job)
    assert report["source_sha256"] == pin
    if kind == "agent_evaluation":
        assert report["market"] and not report["real_market_data_verified"]
    else:
        assert report["experiment"]["status"] == "INSUFFICIENT_SESSIONS"


def test_evolve_replay_deduplicates(tmp_path):
    from scripts.run_agent_evaluation_v2 import synthetic
    import csv
    data = tmp_path / "sessions.csv"
    with data.open("w", newline="") as output:
        writer = csv.DictWriter(output, ["timestamp", "open", "high", "low", "close", "volume"])
        writer.writeheader()
        for i in range(13):
            for row in synthetic(703 + i, "UP" if i % 2 else "DOWN")[:70]:
                stamp = datetime.fromisoformat(row["timestamp"]) + timedelta(days=i)
                writer.writerow(dict(row, timestamp=stamp.isoformat()))
    q = ResearchQueue(tmp_path / "queue")
    job = q.submit("session_review", "sessions", "review", pin=ResearchWorker._digest(data))
    worker = ResearchWorker(q, {"sessions": data}, runner.HANDLERS, ResearchReportStore(tmp_path/"results"))
    worker.run_once()
    assert not Path(q.path + ".diagnostics.sqlite").exists()
    first = runner.checkpoint(worker, job, data)
    second = runner.checkpoint(worker, job, data)
    assert first["added"] and not second["added"]
    assert first["trial_ids"] == second["trial_ids"]
    assert first["independent_evidence_count"] == 0
    data.write_text("changed")
    with pytest.raises(ValueError, match="pinned"):
        runner.checkpoint(worker, job, data)


def test_upgrade_preserves_old_queue(tmp_path):
    import sqlite3
    path = tmp_path / "queue"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE research_jobs (
            id TEXT PRIMARY KEY, request_key TEXT UNIQUE NOT NULL, kind TEXT NOT NULL,
            dataset TEXT NOT NULL, state TEXT NOT NULL, lease TEXT, deadline REAL,
            result TEXT, created REAL NOT NULL)""")
        db.execute("""INSERT INTO research_jobs VALUES
            ('old','r1','backtest','sample','queued',NULL,NULL,NULL,1)""")
    q = ResearchQueue(path)
    assert q.submit("backtest", "sample", "r1") == "old"
    assert q.claim()["id"] == "old"
    assert q.status("old")["attempts"] == 1


def test_watch_handles_failure_then_success(tmp_path, monkeypatch):
    data = fixture(tmp_path / "watch.csv")
    q = ResearchQueue(tmp_path / "queue")
    bad = q.submit("backtest", "watch", "bad", pin="0"*64)
    good = q.submit("backtest", "watch", "good", pin=ResearchWorker._digest(data))
    monkeypatch.setattr(sys, "argv", ["worker", "--queue", q.path, "--csv", str(data),
                                     "--dataset-id", "watch", "--watch",
                                     "--report-dir", str(tmp_path / "reports")])

    def stop(seconds):
        assert seconds == 5
        raise KeyboardInterrupt

    from types import SimpleNamespace
    monkeypatch.setattr(runner, "time", SimpleNamespace(sleep=stop))
    with pytest.raises(KeyboardInterrupt):
        runner.main()
    assert q.status(bad)["state"] == "failed"
    assert q.status(good)["state"] == "succeeded"
