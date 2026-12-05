"""Single-command operator check for the existing offline research system.

Runs fixed, reviewed local entrypoints only. A successful smoke is NOT
real-market, independent-security, deployed-PWA or production acceptance.
No user capital, broker credentials, network provider or actual account is used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
MAX_REPORT_BYTES = 2_000_000

# Each fixed runner must return a successful exit AND explicit scope evidence.
CHECKS = (
    ("historical_research", ("scripts/run_stage25_full_research_audit.py",),
     {"mode": "OFFLINE_SYNTHETIC_RESEARCH_ONLY", "production_ready": False,
      "real_nse_or_banknifty_data_authenticated": False, "live_orders_transmitted": 0}, 240),
    ("paper_safety", ("scripts/run_stage45_paper_entry_smoke.py",),
     {"mode": "SYNTHETIC_OFFLINE_RESEARCH_ONLY", "default_denied": True,
      "fresh_flat_opt_in_passed": True, "first_intent_pending_manual_approval": True,
      "second_parallel_intent_blocked": True, "no_paper_fills": True,
      "global_risk_veto_independently_enforced": False, "production_ready": False,
      "live_orders_transmitted": 0}, 60),
    ("fo_lifecycle_acceptance", ("scripts/run_fo_offline_acceptance.py",),
     {"schema": "titan.fo.operator.synthetic-acceptance.v1",
      "status": "SYNTHETIC_ACCEPTANCE_PASSED", "expected_cases": 319, "passed_cases": 319,
      "actual_market_data_verified": False, "realistic_fo_backtest_verified": False,
      "global_risk_veto_verified": False, "global_capital_authority_verified": False,
      "paper_order_authorized": False, "production_ready": False,
      "live_trading_authorized": False, "broker_orders_transmitted": 0}, 200),
    ("evolve_specialists", ("scripts/run_evolve_specialist_acceptance.py",),
     {"schema": "titan.evolve.specialist-offline-acceptance.v1",
      "status": "FIXED_SYNTHETIC_CYCLE_PASSED", "expected_specialists": 12,
      "observed_specialists": 12, "audit_rows": 12, "llm_enabled": False,
      "real_market_data_verified": False, "all_deployed_agents_verified": False,
      "owner_approval_authenticated": False, "strategy_promotion_authorized": False,
      "generated_code_executed": False, "live_trading_authorized": False,
      "broker_orders_transmitted": 0}, 60),
    ("brokerless_risk_boundary", ("scripts/run_stage56_risk_veto_smoke.py",),
     {"mode": "STAGE56_BROKERLESS_LOCAL_RISK_QA", "accepted_local_qa_screen": True,
      "kill_switch_vetoed": True, "legacy_entrypoints_still_exposed": True,
      "structural_source_scan_complete": True, "global_risk_enforced": False,
      "trusted_market_feed_connected": False, "independently_authenticated_human_identity": False,
      "order_submission_authorized": False, "live_orders_transmitted": 0,
      "production_ready": False}, 60),
    ("python_profile", ("scripts/run_stage221_performance_profile.py", "--warmups", "1",
                        "--iterations", "1", "--samples", "3"),
     {"schema": "titan.stage221.synthetic_python_bench.v1",
      "real_market_latency_verified": False, "rust_rewrite_authorized": False,
      "live_trading_authorized": False}, 60),
    ("final_offline_audit", ("scripts/run_stage224_final_audit.py",),
     {"schema": "titan.stage224.final_offline_review.v1", "production_release": "NO_GO",
      "rust_integration": "NO_GO", "live_trading_authorized": False}, 60),
)


def _same_literal(value, expected):
    return type(value) is type(expected) and value == expected


def _strict_object(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate JSON key")
        result[k] = v
    return result


def _reject_constant(_):
    raise ValueError("non-finite JSON constant")


def _read_bounded(stream):
    stream.seek(0)
    data = stream.read(MAX_REPORT_BYTES + 1)
    if len(data) > MAX_REPORT_BYTES:
        raise ValueError("runner output exceeded report limit")
    return data


def _validate_report(name, raw, expected):
    report = json.loads(raw.decode("utf-8"), object_pairs_hook=_strict_object,
                        parse_constant=_reject_constant)
    if type(report) is not dict or any(
            k not in report or not _same_literal(report[k], v) for k,v in expected.items()):
        raise ValueError("runner evidence scope mismatch")
    if name == "historical_research":
        rows = report.get("synthetic_historical_backtests")
        if (type(rows) is not list or len(rows) != 2
                or any(type(r) is not dict or r.get("market_realism_verified") is not False
                       or type(r.get("strategies")) is not int or r["strategies"] <= 0 for r in rows)):
            raise ValueError("missing synthetic scorecards")
    elif name == "fo_lifecycle_acceptance":
        digest = report.get("receipt_sha256")
        if type(digest) is not str or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise ValueError("missing synthetic lifecycle test receipt")
    elif name == "evolve_specialists":
        from nexus_titan.self_improvement.agents import DEFAULT_SPECIALIST_AGENTS
        # Source checkout only: the operator entrypoint invokes repository scripts.
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from scripts.run_evolve_specialist_acceptance import EXPECTED as ACCEPTANCE_STATUSES


        rows = report.get("specialists")
        expected_roles = {agent.agent_id for agent in DEFAULT_SPECIALIST_AGENTS}
        if (type(rows) is not list or len(rows) != len(expected_roles)
                or any(type(row) is not dict or type(row.get("agent_id")) is not str
                       or type(row.get("status")) is not str for row in rows)):
            raise ValueError("invalid specialist acceptance rows")
        roles = {row["agent_id"]: row["status"] for row in rows}
        if (roles.keys() != expected_roles or roles.keys() != ACCEPTANCE_STATUSES.keys()
                or any(status not in ACCEPTANCE_STATUSES[role] for role, status in roles.items())):
            raise ValueError("unsafe or incomplete specialist acceptance")
    elif name == "python_profile":
        rows = report.get("profile")
        if (type(rows) is not list or len(rows) != 4
                or any(type(r) is not dict or r.get("live_trading_authorized") is not False
                       or r.get("rust_rewrite_authorized") is not False
                       or r.get("real_market_latency_verified") is not False for r in rows)):
            raise ValueError("missing bounded synthetic profiles")
    elif name == "final_offline_audit":
        receipt = report.get("receipt")
        if (type(receipt) is not dict
                or receipt.get("accepted_for_offline_evidence_record") is not True
                or receipt.get("parent_sources_pinned_locally") is not True
                or any(receipt.get(k) is not False for k in (
                    "authoritative_github_ci_verified", "external_market_data_verified",
                    "production_replacement_authorized", "broker_orders_authorized",
                    "live_trading_authorized"))):
            raise ValueError("unsafe final offline audit receipt")
    return hashlib.sha256(raw).hexdigest()


def _run(name, args, expected, timeout, home):
    start = time.monotonic()
    # Do not pass arbitrary inherited credentials, Python hooks or pytest flags.
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR")
           if k in os.environ}
    env.update(HOME=str(home), PYTHONPATH=str(ROOT/"src"), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    result = {"check": name, "status": "FAILED", "return_code": None, "output_sha256": ""}
    try:
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            completed = subprocess.run([sys.executable, *args], cwd=ROOT, env=env,
                                       stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                       timeout=timeout, check=False)
            result["return_code"] = completed.returncode
            if completed.returncode != 0:
                raise ValueError("nonzero runner exit")
            raw = _read_bounded(out)
            result["output_sha256"] = (_validate_report(name, raw, expected)
                                       if expected is not None else hashlib.sha256(raw).hexdigest())
            result["status"] = "PASSED"
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError, subprocess.TimeoutExpired) as exc:
        # Do not print raw subprocess output or potentially sensitive paths.
        result["failure_type"] = type(exc).__name__
    result["elapsed_ms"] = round((time.monotonic() - start)*1000)
    return result


def run_readiness(*, full=False):
    if type(full) is not bool:
        raise ValueError("explicit boolean full-check selection required")
    if sys.version_info < (3, 11):
        raise RuntimeError("Python 3.11 or newer required")
    checks = (("full_regression", ("scripts/run_project_validation.py",), None, 900),) + CHECKS if full else CHECKS
    rows = []
    with tempfile.TemporaryDirectory(prefix="titan-readiness-home-") as home:
        for name, args, expected, timeout in checks:
            result = _run(name, args, expected, timeout, Path(home))
            rows.append(result)
            if result["status"] != "PASSED":
                break
    success = len(rows) == len(checks) and all(r["status"] == "PASSED" for r in rows)
    return {
        "schema": "titan.operator.offline_readiness.v1",
        "mode": "OFFLINE_SYNTHETIC_RESEARCH_ONLY",
        "status": "LOCAL_SMOKE_PASSED" if success else "BLOCKED_LOCAL_FAILURE",
        "full_regression_requested": full,
        "full_regression_passed_locally": full and success,
        "checks_expected": len(checks), "checks_executed": len(rows), "checks": rows,
        "external_github_ci_verified": False, "licensed_market_data_verified": False,
        "global_risk_veto_verified": False, "owner_only_pwa_verified": False,
        "production_ready": False, "strategy_promotion_authorized": False,
        "live_trading_authorized": False,
        "remaining_acceptance": ["exact-head CI and owner source review",
          "licensed point-in-time F&O history and broker cost/margin reconciliation",
          "mandatory all-path risk and capital controls", "real-data OOS and forward paper trial",
          "representative recovery, independent security and authenticated private PWA"],
    }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--full", action="store_true", help="also run the full local regression")
    args = p.parse_args(argv)
    try:
        report = run_readiness(full=args.full)
    except (OSError, ValueError, RuntimeError) as exc:
        print(json.dumps({"status": "BLOCKED_LOCAL_FAILURE", "failure_type": type(exc).__name__,
                          "live_trading_authorized": False}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0 if report["status"] == "LOCAL_SMOKE_PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
