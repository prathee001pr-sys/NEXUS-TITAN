"""Synthetic operator acceptance report contract; no real market data."""
import importlib.util
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("fo_acceptance",ROOT/"scripts/run_fo_offline_acceptance.py")
runner=importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def fixture():
    tree=ET.Element("testsuites")
    suite=ET.SubElement(tree,"testsuite",tests=str(runner.EXPECTED_CASES),errors="0",failures="0",skipped="0")
    for classname, name in sorted(runner.EXPECTED_IDENTITIES):
        ET.SubElement(suite, "testcase", classname=classname, name=name)
    return tree,suite


def test_complete_fixed_case_set_required():
    tree,_=fixture()
    assert runner.EXPECTED_CASES==319
    assert len(runner.validate_xml(ET.tostring(tree)))==64


@pytest.mark.parametrize("field",["errors","failures","skipped","tests"])
def test_suite_failures_or_incomplete_count_block(field):
    tree,suite=fixture()
    suite.set(field,"1")
    with pytest.raises(ValueError):
        runner.validate_xml(ET.tostring(tree))


@pytest.mark.parametrize("mutation",["duplicate","missing","wrong-group","wrong-parameter","substitute-module","failure"])
def test_case_level_mismatch_blocks(mutation):
    tree,suite=fixture()
    cases=list(suite)
    if mutation=="duplicate":
        cases[1].attrib.update(cases[0].attrib)
    elif mutation=="missing":
        suite.remove(cases[0])
    elif mutation=="wrong-group":
        cases[0].set("classname","unknown")
    elif mutation=="wrong-parameter":
        case=next(c for c in cases if "[" in c.get("name"))
        case.set("name",case.get("name").split("[")[0]+"[another-scenario]")
    elif mutation=="substitute-module":
        cases[0].set("classname","different."+cases[0].get("classname").split(".")[-1])
    else:
        ET.SubElement(cases[0],"failure")
    with pytest.raises(ValueError):
        runner.validate_xml(ET.tostring(tree))


@pytest.mark.parametrize("raw",[b"",b"<!DOCTYPE a><a/>",b"a"*256001])
def test_invalid_or_excessive_receipt_blocks(raw):
    with pytest.raises(ValueError):
        runner.validate_xml(raw)


def test_runner_excludes_credentials_and_stops_on_failure(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setenv("BROKER_SECRET","synthetic-test-placeholder")
    monkeypatch.setenv("PYTEST_ADDOPTS","--collect-only")
    def failed(args,**kwargs):
        assert "BROKER_SECRET" not in kwargs["env"]
        assert "PYTEST_ADDOPTS" not in kwargs["env"]
        assert kwargs["env"]["PYTEST_DISABLE_PLUGIN_AUTOLOAD"]=="1"
        assert kwargs["timeout"]==180
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(runner.subprocess,"run",failed)
    result=runner.run_acceptance()
    assert result["status"]=="BLOCKED" and result["passed_cases"]==0
    assert result["production_ready"] is False and result["live_trading_authorized"] is False


@pytest.mark.parametrize("old_count",[31,68,103,127,138,145,154,177,203,217,239,250,256,261,266,273,279,284,291,295,299,302,306,311])
def test_legacy_case_receipt_cannot_pass(old_count):
    tree,suite=fixture()
    suite.set("tests",str(old_count))
    for case in list(suite)[old_count:]:
        suite.remove(case)
    with pytest.raises(ValueError,match="incomplete"):
        runner.validate_xml(ET.tostring(tree))


@pytest.mark.parametrize("encoding",["utf-16","utf-16-le","utf-16-be","utf-32"])
def test_non_utf8_receipt_blocks_hidden_declarations(encoding):
    raw='<!DOCTYPE a [<!ENTITY x "synthetic">]><a>&x;</a>'.encode(encoding)
    with pytest.raises(ValueError):
        runner.validate_xml(raw)


def test_acceptance_executes_exact_pinned_nodes(monkeypatch):
    from types import SimpleNamespace
    def capture(args, **kwargs):
        nodes = [arg for arg in args if arg.startswith("tests/") and "::" in arg]
        assert len(nodes) == len(set(nodes)) == runner.EXPECTED_CASES
        identities = {(path.removesuffix(".py").replace("/", "."), name)
                      for path, name in (node.split("::", 1) for node in nodes)}
        assert identities == runner.EXPECTED_IDENTITIES
        assert "tests/test_fo_historical_coverage.py::test_corrupted_regime_receipt_blocks[authority]" in nodes
        assert "tests/test_fo_historical_coverage.py::test_corrupted_regime_receipt_blocks" not in nodes
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(runner.subprocess, "run", capture)
    assert runner.run_acceptance()["status"] == "BLOCKED"
