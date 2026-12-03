"""Run a fixed, synthetic Indian F&O operator acceptance suite.

Uses existing end-to-end fixtures and the actual selected-account pipeline.
Never accepts real inputs, connects providers, loads user keys or places orders.
A local test pass is not production or real-data paper-trading acceptance.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
# Explicit test groups and expected parametrized case counts.
GROUPS = (
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_closed_trade_complete_pipeline_partial_fills_charges_dashboard_and_restart", 4),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_denied_permission_never_reserves_capital", 5),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_duplicate_fill_and_close_cannot_double_debit_or_credit", 1),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_kill_stop_recovery_and_protective_reduce_only_exit", 1),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_missing_fee_or_wrong_execution_price_is_rejected", 1),
    ("tests/test_stage95_fo_closed_trade_pipeline.py", "test_tampered_durable_ledger_is_not_reported_as_valid_dashboard", 1),
    ("tests/test_stage86_mandatory_fo_risk.py", "test_raw_reserve_and_fill_cannot_skip_risk_boundary", 1),
    ("tests/test_stage86_mandatory_fo_risk.py", "test_legacy_stage77_gateway_cannot_bypass_selected_account_boundary", 1),
    ("tests/test_stage83_fo_capital_reconciliation.py", "test_per_underlying_gross_commitment_not_just_pending_hold", 1),
    ("tests/test_stage96_real_stage95_integration.py", "test_actual_stage95_closed_trade_pipeline_and_accounting", 1),
    ("tests/test_stage96_real_stage95_integration.py", "test_actual_stage95_open_without_market_evidence_has_no_equity", 1),
    ("tests/test_fo_local_intake.py", "test_full_session_predeclared_oos_profile", 2),
)
EXPECTED_CASES = sum(g[2] for g in GROUPS)
MAX_XML_BYTES = 256_000


def validate_xml(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_XML_BYTES:
        raise ValueError("bounded acceptance receipt required")
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("unsupported XML declaration")
    tree = ET.fromstring(raw)
    suites = [tree] if tree.tag == "testsuite" else list(tree) if tree.tag == "testsuites" else []
    if len(suites) != 1 or suites[0].tag != "testsuite":
        raise ValueError("expected one acceptance suite")
    suite = suites[0]
    if (suite.get("tests") != str(EXPECTED_CASES) or
            any(suite.get(k) != "0" for k in ("errors", "failures", "skipped"))):
        raise ValueError("incomplete or failed acceptance suite")
    cases = suite.findall("testcase")
    if len(cases) != EXPECTED_CASES:
        raise ValueError("missing acceptance cases")
    expected = {(Path(path).stem, name): n for path, name, n in GROUPS}
    observed = {key: 0 for key in expected}
    identities = set()
    for case in cases:
        name = case.get("name", "")
        cls = case.get("classname", "").split(".")[-1]
        identity = (cls, name)
        key = (cls, name.split("[", 1)[0])
        if (identity in identities or key not in expected or
                any(case.find(tag) is not None for tag in ("error", "failure", "skipped"))):
            raise ValueError("unexpected, duplicate or unsuccessful acceptance case")
        identities.add(identity)
        observed[key] += 1
    if observed != expected:
        raise ValueError("acceptance group coverage mismatch")
    return hashlib.sha256(raw).hexdigest()


def run_acceptance():
    result = {"schema": "titan.fo.operator.synthetic-acceptance.v1",
              "status": "BLOCKED", "expected_cases": EXPECTED_CASES,
              "passed_cases": 0, "receipt_sha256": None,
              "actual_market_data_verified": False, "realistic_fo_backtest_verified": False,
              "global_risk_veto_verified": False, "global_capital_authority_verified": False,
              "paper_order_authorized": False, "production_ready": False,
              "live_trading_authorized": False, "broker_orders_transmitted": 0}
    try:
        with tempfile.TemporaryDirectory(prefix="titan-fo-acceptance-") as tmp:
            home = Path(tmp)
            xml = home / "acceptance.xml"
            env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR")
                   if k in os.environ}
            env.update(HOME=tmp, PYTHONPATH=str(ROOT/"src"), PYTHONNOUSERSITE="1",
                       PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
            args = [sys.executable, "-m", "pytest", "-o", "addopts=", "-q",
                    "-p", "no:cacheprovider", "-W", "error::ResourceWarning",
                    "--junitxml", str(xml), "--basetemp", str(home/"test-data"),
                    *[path+"::"+name for path,name,_ in GROUPS]]
            with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
                proc = subprocess.run(args,cwd=ROOT,env=env,stdin=subprocess.DEVNULL,
                                      stdout=out,stderr=err,timeout=180,check=False)
            if proc.returncode != 0:
                raise ValueError("acceptance test failure")
            with xml.open("rb") as f:
                raw = f.read(MAX_XML_BYTES+1)
            result["receipt_sha256"] = validate_xml(raw)
            result["passed_cases"] = EXPECTED_CASES
            result["status"] = "SYNTHETIC_ACCEPTANCE_PASSED"
    except (OSError, ValueError, ET.ParseError, subprocess.TimeoutExpired) as exc:
        result["failure_type"] = type(exc).__name__
    return result


def main():
    if len(sys.argv) != 1:
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False}))
        return 2
    result = run_acceptance()
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
    return 0 if result["status"] == "SYNTHETIC_ACCEPTANCE_PASSED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
