"""Read-only review of the latest Android synthetic job. No queue writes or keys."""

import argparse, hashlib, json, re, sqlite3, sys, tempfile
from contextlib import closing
from pathlib import Path
from collections import Counter
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from scripts.run_contract_batch import (
    partition,
    evaluate,
    read_bounded_regular_file,
    IST,
)
from nexus_titan.ai_agents.agent_system import MetaAgentCoordinator
from nexus_titan.self_improvement.agents import EvolutionAgentContext, SelfAnalysisAgent
from nexus_titan.research_job_worker import enforce_research


def unique(pairs):
    d = dict(pairs)
    if len(d) != len(pairs):
        raise ValueError("duplicate")
    return d


def load(path, limit):
    return json.loads(read_bounded_regular_file(path, limit), object_pairs_hook=unique)


def latest(home, job_id=None):
    path = home / "queue.sqlite"
    if path.is_symlink() or not path.is_file():
        raise ValueError("queue")
    with closing(
        sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=3)
    ) as db:
        db.execute("PRAGMA query_only=ON")
        return db.execute(
            """SELECT id,state,pin,result,attempts FROM research_jobs
            WHERE kind='contract_batch' AND dataset='synthetic' AND request_key GLOB 'android-*'
            AND (? IS NULL OR id=?) ORDER BY created DESC, rowid DESC LIMIT 1""",
            (job_id, job_id),
        ).fetchone()


def verified(home, row):
    _, _, pin, payload, _ = row
    if not re.fullmatch("[0-9a-f]{64}", pin or "") or load(
        home / "catalog.json", 65536
    ) != {"synthetic": ["contract_batch", pin]}:
        raise ValueError("catalog")
    result = json.loads(payload, object_pairs_hook=unique)
    enforce_research(result)
    digest = result["report_sha256"]
    if (
        not re.fullmatch("[0-9a-f]{64}", digest)
        or result["dataset_sha256"] != pin
        or result["report_ref"]["sha256"] != digest
        or result["research_only"] is not True
        or result.get("live_trading_authorized") is not False
        or result.get("paper_order_authorized") is not False
    ):
        raise ValueError("reference")
    raw = read_bounded_regular_file(home / "inputs" / "synthetic", 1024 * 1024)
    stored = read_bounded_regular_file(home / "reports" / (digest + ".json"), 4194304)
    if (
        hashlib.sha256(raw).hexdigest() != pin
        or hashlib.sha256(stored).hexdigest() != digest
        or len(stored) != result["report_ref"]["bytes"]
    ):
        raise ValueError("digest")
    groups = partition(raw)
    if (
        len(groups) != 2
        or {key[1][2] for key in groups} != {"CE", "PE"}
        or any(len(g) != 80 for g in groups.values())
    ):
        raise ValueError("unexpected profile")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "source.csv"
        copy.write_bytes(raw)
        report = evaluate(copy)
    enforce_research(report)
    if (
        json.dumps(
            report, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
        != stored
    ):
        raise ValueError("replay")
    return groups, report, digest


def analyze(rows):
    agent = MetaAgentCoordinator()
    bars = []
    decisions = Counter()
    for row in rows:
        stamp = datetime.fromisoformat(row["timestamp"])
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=IST)
        if bars and stamp - datetime.fromisoformat(bars[-1]["timestamp"]) != timedelta(
            minutes=1
        ):
            raise ValueError("gap")
        bars.append(
            dict(
                timestamp=stamp.isoformat(),
                **{k: float(row[k]) for k in ("open", "high", "low", "close", "volume")}
            )
        )
        if len(bars) < 20:
            continue
        # Explicit stressed daily loss must prevent every candidate BUY.
        r = agent.process_cycle(
            bars[-20:], float(row["capital"]), 0, 0, 5, 0, bars[-1]["close"] * 0.95
        )
        side = r["analyst_assessment"].decision
        if side not in ("BUY", "SELL", "HOLD"):
            raise ValueError("unexpected signal")
        if side == "BUY":
            if (
                r["action"] != "VETO"
                or r["vetoed"] is not True
                or r["risk_result"].quantity != 0
            ):
                raise ValueError("veto")
        elif r["action"] != "HOLD":
            raise ValueError("unexpected action")
        decisions[side] += 1
    return dict(analyst=dict(decisions), stress_vetoes=decisions["BUY"])


def review(home, job_id=None):
    def selected():
        return latest(home) if job_id is None else latest(home, job_id)

    if home.is_symlink() or any((home / k).is_symlink() for k in ("inputs", "reports")):
        raise ValueError("link")
    row = selected()
    base = dict(
        synthetic=True,
        production_verified=False,
        live_trading_authorized=False,
        paper_order_authorized=False,
        broker_orders_transmitted=0,
    )
    if row is None:
        return dict(base, state="NO_JOB")
    if not re.fullmatch("[a-f0-9]{32}", row[0]):
        raise ValueError("invalid job id")
    if row[1] != "succeeded":
        if row[1] not in ("failed", "running", "queued", "cancelled"):
            raise ValueError("unknown state")
        return dict(base, state=row[1].upper())
    groups, report, digest = verified(home, row)
    results = {key[1][2]: analyze(rows) for key, rows in groups.items()}
    counts = Counter()
    for trial in report["trials"]:
        if len(trial["scores"]) != 8:
            raise ValueError("strategy roster")
        for scores in trial["scores"].values():
            for case in ("base", "stress"):
                s = scores[case]
                metrics = dict(
                    total_trades=s["total_trades"],
                    max_drawdown_pct=s["max_drawdown_percent"],
                    expectancy=s["expectancy"],
                    profit_factor=s["profit_factor"],
                )
                outcome = SelfAnalysisAgent().run(
                    EvolutionAgentContext(None, {"performance_metrics": metrics})
                )
                if outcome.status not in ("REVIEW_REQUIRED", "COMPLETED"):
                    raise ValueError("analysis")
                counts[outcome.status] += 1
    if selected() != row:
        raise ValueError("queue changed")
    return dict(
        base,
        state="REPLAY_MATCH",
        job=row[0][:8],
        report_hash=digest[:12],
        contracts=results,
        self_analysis=dict(counts),
        reviewed_utc=datetime.now(timezone.utc).isoformat(),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        result = review(args.directory)
    except Exception:
        sys.exit(
            "REVIEW BLOCKED: check queue, source, report and release compatibility"
        )
    print(json.dumps(result, indent=2, allow_nan=False))
    sys.exit(0 if result["state"] == "REPLAY_MATCH" else 1)
