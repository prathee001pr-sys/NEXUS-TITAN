"""Offline operator entrypoint: scope, failure, and bounded-runner contracts."""
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("offline_readiness",ROOT/"scripts/run_titan_offline_readiness.py")
runner=importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def valid_report(name, expected):
    obj=dict(expected)
    if name=="historical_research":
        obj["synthetic_historical_backtests"]=[{"market_realism_verified":False,"strategies":8}]*2
    elif name=="fo_lifecycle_acceptance":
        obj["receipt_sha256"]="a"*64
    elif name == "evolve_specialists":
        from scripts.run_evolve_specialist_acceptance import EXPECTED
        obj["specialists"] = [{"agent_id": name, "status": statuses[0]}
                              for name, statuses in EXPECTED.items()]
    elif name=="python_profile":
        obj["profile"]=[{"live_trading_authorized":False,"rust_rewrite_authorized":False,
                         "real_market_latency_verified":False}]*4
    elif name=="final_offline_audit":
        obj["receipt"]={"accepted_for_offline_evidence_record":True,"parent_sources_pinned_locally":True,
            **{k:False for k in ("authoritative_github_ci_verified","external_market_data_verified",
            "production_replacement_authorized","broker_orders_authorized","live_trading_authorized")}}
    return obj


@pytest.mark.parametrize("name,args,expected,timeout",runner.CHECKS)
def test_fixed_report_contract(name,args,expected,timeout):
    data=valid_report(name,expected)
    assert len(runner._validate_report(name,json.dumps(data).encode(),expected))==64
    key=next(k for k,v in expected.items() if v is False)
    data[key]=0
    with pytest.raises(ValueError):
        runner._validate_report(name,json.dumps(data).encode(),expected)


@pytest.mark.parametrize("raw",[b'{"x":false,"x":false}',b'{"x":NaN}',b'[]',b'{"x":0}'])
def test_invalid_json_or_coerced_flag_rejected(raw):
    with pytest.raises(ValueError):
        runner._validate_report("generic",raw,{"x":False})


def test_child_environment_and_timeout(monkeypatch,tmp_path):
    monkeypatch.setenv("BROKER_SECRET","not-a-real-secret")
    monkeypatch.setenv("PYTEST_ADDOPTS","--ignore=tests")
    def fake(cmd,**kwargs):
        assert cmd[1]=="scripts/run_stage25_full_research_audit.py"
        assert kwargs["timeout"]==240 and kwargs["cwd"]==ROOT
        assert "BROKER_SECRET" not in kwargs["env"] and "PYTEST_ADDOPTS" not in kwargs["env"]
        raise subprocess.TimeoutExpired(cmd,240)
    monkeypatch.setattr(runner.subprocess,"run",fake)
    row=runner._run(*runner.CHECKS[0],tmp_path)
    assert row["status"]=="FAILED" and row["failure_type"]=="TimeoutExpired"


def test_nonzero_exit_cannot_pass(monkeypatch,tmp_path):
    def fake(cmd,**kwargs):
        kwargs["stdout"].write(b'{}')
        return subprocess.CompletedProcess(cmd,1)
    monkeypatch.setattr(runner.subprocess,"run",fake)
    assert runner._run(*runner.CHECKS[0],tmp_path)["status"]=="FAILED"


@pytest.mark.parametrize("full",[False,True])
def test_success_still_denies_external_authority(monkeypatch,full):
    monkeypatch.setattr(runner,"_run",lambda name,*a:{"check":name,"status":"PASSED"})
    r=runner.run_readiness(full=full)
    assert r["checks_executed"] == 7 + int(full)
    assert r["status"]=="LOCAL_SMOKE_PASSED" and r["full_regression_passed_locally"] is full
    assert all(r[k] is False for k in ("live_trading_authorized","production_ready",
          "licensed_market_data_verified","external_github_ci_verified","owner_only_pwa_verified"))


def test_first_failure_stops_later_checks(monkeypatch):
    seen=[]
    def fail(name,*a):
        seen.append(name)
        return {"check":name,"status":"FAILED"}
    monkeypatch.setattr(runner,"_run",fail)
    r=runner.run_readiness(full=True)
    assert seen==["full_regression"]
    assert r["status"]=="BLOCKED_LOCAL_FAILURE"
    assert not r["full_regression_passed_locally"] and not r["live_trading_authorized"]


def test_full_flag_exact_boolean():
    with pytest.raises(ValueError):
        runner.run_readiness(full=1)


@pytest.mark.parametrize("fault", ["duplicate", "promotion"])
def test_specialist_receipt_must_preserve_roles_and_review_gate(fault):
    check = next(check for check in runner.CHECKS if check[0] == "evolve_specialists")
    data = valid_report(check[0], check[2])
    rows = data["specialists"]
    if fault == "duplicate":
        rows[-1]["agent_id"] = rows[0]["agent_id"]
    else:
        rows[-1]["status"] = "PROMOTED"
    with pytest.raises(ValueError):
        runner._validate_report(check[0], json.dumps(data).encode(), check[2])


@pytest.mark.parametrize("role,status", [
    ("KNOWLEDGE_DISCOVERY", "SKIPPED"),
    ("DEEP_RESEARCH", "BLOCKED"),
    ("EXPERIMENTATION", "UNKNOWN"),
    ("ADVERSARIAL_RED_TEAM", "COMPLETED"),
    ("EVOLUTION_MANAGER", "INCOMPLETE"),
])
def test_specialist_receipt_rejects_nonaccepted_status(role,status):
    check = next(c for c in runner.CHECKS if c[0] == "evolve_specialists")
    data = valid_report(check[0], check[2])
    next(row for row in data["specialists"] if row["agent_id"] == role)["status"] = status
    with pytest.raises(ValueError, match="specialist"):
        runner._validate_report(check[0], json.dumps(data).encode(), check[2])


@pytest.mark.parametrize("flag,bad", [
    ("kill_switch_vetoed", False), ("structural_source_scan_complete", False),
    ("legacy_entrypoints_still_exposed", False), ("global_risk_enforced", True),
    ("order_submission_authorized", True), ("live_orders_transmitted", True),
])
def test_operator_risk_check_rejects_bad_or_overclaimed_receipt(flag,bad):
    check = next(c for c in runner.CHECKS if c[0] == "brokerless_risk_boundary")
    report = valid_report(check[0], check[2])
    report[flag] = bad
    with pytest.raises(ValueError, match="scope"):
        runner._validate_report(check[0], json.dumps(report).encode(), check[2])
