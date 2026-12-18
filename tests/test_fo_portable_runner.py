"""Invoke the delivered zipapp with site packages disabled and outside the checkout."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
from zipfile import ZipFile

import pytest

from scripts.build_fo_runner import build
from scripts.run_fo_local_intake import run_local_intake

ROOT = Path(__file__).resolve().parents[1]
raw_command = runpy.run_path(str(ROOT / "tests/test_private_fo_replay_cli.py"))["command"]
policy = runpy.run_path(str(ROOT / "tests/test_fo_flat_cash_sequence.py"))["policy"]


@pytest.fixture
def app(tmp_path):
    archive = tmp_path / "TITAN portable.pyz"
    build(archive)
    return archive


def invoke(app, *args, code=0):
    result = subprocess.run([sys.executable, "-I", "-S", str(app), *map(str, args)],
                            cwd=app.parent, capture_output=True, text=True, timeout=30)
    assert result.returncode == code, (result.stdout, result.stderr)
    return result.stdout


def test_reproducible_artifact_and_demo_parity(app, tmp_path):
    other = tmp_path / "rebuilt.pyz"
    assert build(other) == hashlib.sha256(app.read_bytes()).hexdigest()
    assert app.read_bytes() == other.read_bytes()
    with ZipFile(app) as archive:
        samples = {name for name in archive.namelist() if not name.endswith(".py")}
        assert samples == {
            "examples/fo_quote_replay/" + name for name in
            ("intake.json", "future.json", "options.json", "replay.json", "depth.json",
             "future/future.csv", "options/chain_0.csv", "options/chain_1.csv")
        }
    direct = run_local_intake(ROOT / "examples/fo_quote_replay", quote_replay="replay.json")
    assert json.loads(invoke(app, "demo", "--json")) == {"input_kind": "FABRICATED_DEMO", **direct}
    assert "INR -30.39" in invoke(app, "demo")


def test_private_workflow_from_raw_csv_to_reconciled_sequence(app, tmp_path):
    args, output = raw_command(tmp_path)
    prepared = json.loads(invoke(app, "prepare", *args[2:], "--verify-replay"))
    evidence_sha = prepared["preparation_evidence_sha256"]
    verified = json.loads(invoke(app, "verify", "--root", output, "--evidence-sha256", evidence_sha))
    assert prepared["verified_replay"] == verified
    intake = json.loads(invoke(app, "intake", "--root", output, "--quote-replay", "replay.json"))
    assert intake["quote_replay"] == verified["quote_replay"]
    rows = [dict(folder=output.name, evidence_sha256=evidence_sha, underlying="NIFTY", session_date="2026-11-02")]
    policy_sha = policy(tmp_path, rows, consecutive_loss_stop=1)
    manifest_sha = hashlib.sha256((tmp_path / "batch.json").read_bytes()).hexdigest()
    batch = json.loads(invoke(app, "batch", "--root", tmp_path, "--manifest-sha256", manifest_sha))
    sequence = json.loads(invoke(app, "sequence", "--root", tmp_path, "--policy-sha256", policy_sha, code=3))
    assert sequence["status"] == "STOPPED_RESEARCH_LIMIT"
    assert sequence["selected_case_statistics"]["closed_case_net_pnl_sum_paise"] == sequence["net_closed_pnl_paise"]
    assert batch["by_underlying"]["NIFTY"]["mean_closed_case_net_pnl_paise"] == sequence["by_underlying"]["NIFTY"]["mean_closed_case_net_pnl_paise"]
    assert sequence["by_underlying"]["BANKNIFTY"]["entry_fill_pct"] is None
    assert sequence["broker_orders_transmitted"] == 0
    bad = json.loads(invoke(app, "verify", "--root", output, "--evidence-sha256", "0" * 64, code=2))
    assert bad["status"] == "BLOCKED"


def test_private_input_failure_is_sanitized(app, tmp_path):
    result = invoke(app, "intake", "--root", tmp_path / "private-file", code=2)
    assert str(tmp_path) not in result
    assert json.loads(result)["status"] == "BLOCKED"


def test_embedded_notebook_executes_the_delivered_binary(app, tmp_path):
    from scripts.build_fo_runner import write_notebook

    notebook = tmp_path / "NEXUS_TITAN_FO.ipynb"
    write_notebook(app, notebook)
    document = json.loads(notebook.read_text(encoding="utf-8"))
    assert document["nbformat"] == 4
    statements = ["".join(cell["source"]) for cell in document["cells"] if cell["cell_type"] == "code"]
    script = tmp_path / "run_notebook_cells.py"
    script.write_text("\n\n".join(statements) + "\nprint(hashlib.sha256(runner.read_bytes()).hexdigest())\n")
    result = subprocess.run([sys.executable, "-I", "-S", str(script)], cwd=tmp_path,
                            text=True, capture_output=True, timeout=30, check=True)
    assert "INR -30.39" in result.stdout
    assert hashlib.sha256(app.read_bytes()).hexdigest() in result.stdout
    assert invoke(app) == invoke(app, "demo")


def test_portable_prepare_preserves_private_output_boundary(app, tmp_path):
    args, output = raw_command(tmp_path)
    checkout = tmp_path / "source"
    (checkout / "scripts").mkdir(parents=True)
    (checkout / "scripts/prepare_fo_intake.py").touch()
    (checkout / "src/nexus_titan").mkdir(parents=True)
    output = checkout / output.name
    args[args.index("--output") + 1] = str(output)
    reply = json.loads(invoke(app, "prepare", *args[2:], code=2))
    assert reply["status"] == "BLOCKED" and not output.exists()


def test_portable_vendor_screen_and_pair_audit(app,tmp_path):
    args,_=raw_command(tmp_path)
    def value(flag):
        return args[args.index(flag)+1]
    for role in ("futures","options"):
        flags=("--role",role,"--csv",value("--"+role),
               "--mapping",value("--"+role+"-map"))
        header=json.loads(invoke(app,"screen-header",*flags))
        assert header["status"]=="HEADER_COVERAGE_ONLY"
        assert header["live_trading_authorized"] is False
        rows=json.loads(invoke(app,"screen-rows",*flags,"--date",value("--date")))
        assert rows["live_trading_authorized"] is False
        assert rows["broker_orders_transmitted"]==0
    pair=json.loads(invoke(app,"audit-pair",*[
        item for flag in ("--futures","--options","--master","--futures-map",
                          "--options-map","--date","--underlying")
        for item in (flag,value(flag))]))
    assert pair["live_trading_authorized"] is False
    assert pair["broker_orders_transmitted"]==0


@pytest.mark.parametrize("command",["screen-header","screen-rows"])
def test_portable_screen_denies_nonregular_or_linked_files(app,tmp_path,command):
    args,_=raw_command(tmp_path)
    mapping=args[args.index("--futures-map")+1]
    actual=Path(args[args.index("--futures")+1])
    link=tmp_path/"linked.csv"
    link.symlink_to(actual)
    for source in (link,tmp_path):
        flags=["--role","futures","--csv",source,"--mapping",mapping]
        if command=="screen-rows":
            flags+=["--date","2026-11-02"]
        result=invoke(app,command,*flags,code=2)
        assert str(tmp_path) not in result
        assert json.loads(result)["status"]=="BLOCKED"


def test_notebook_result_preserves_valid_sequence_stop(app,tmp_path):
    from scripts.build_fo_runner import write_notebook
    notebook=tmp_path/"runner.ipynb"
    write_notebook(app,notebook)
    doc=json.loads(notebook.read_text())
    cells=["".join(c["source"]) for c in doc["cells"] if c["cell_type"]=="code"]
    namespace={}
    exec(cells[0],namespace)
    try:
        exec(cells[1],namespace)
        args,output=raw_command(tmp_path)
        prep=json.loads(namespace["titan"]("prepare",*args[2:]))
        rows=[dict(folder=output.name,evidence_sha256=prep["preparation_evidence_sha256"],
                   underlying="NIFTY",session_date="2026-11-02")]
        digest=policy(tmp_path,rows,consecutive_loss_stop=1)
        flags=("sequence","--root",str(tmp_path),"--policy-sha256",digest)
        code,report=namespace["titan_result"](*flags)
        assert code==3 and json.loads(report)["status"]=="STOPPED_RESEARCH_LIMIT"
        assert json.loads(namespace["titan"](*flags))==json.loads(report)
        with pytest.raises(RuntimeError,match="blocked"):
            namespace["titan"]("verify","--root",str(output),"--evidence-sha256","0"*64)
    finally:
        namespace["titan_session"].cleanup()


def test_portable_discovers_replay_windows(app,tmp_path):
    args,_=raw_command(tmp_path)
    def value(flag):
        return args[args.index(flag)+1]
    flags=[item for flag in ("--futures","--options","--master","--futures-map",
                           "--options-map","--date","--underlying")
           for item in (flag,value(flag))]
    result=json.loads(invoke(app,"audit-pair",*flags,"--discover-windows","--window-limit","1"))
    assert result["status"]=="DECLARED_WINDOW_INVENTORY_ONLY"
    assert result["matching_two_minute_pair_windows"]==1
    assert result["windows_returned"]==1
    assert result["directional_cases_with_one_lot_displayed_depth"]==2
    assert result["live_trading_authorized"] is False
    assert result["broker_orders_transmitted"]==0
    blocked=json.loads(invoke(app,"audit-pair",*flags,"--discover-windows","--window-limit","0",code=2))
    assert blocked["status"]=="BLOCKED"


def test_portable_historical_coverage(app, tmp_path):
    import shutil
    session = tmp_path / "session"
    shutil.copytree(ROOT / "examples/fo_quote_replay", session)
    identity = {"underlying": "NIFTY", "session_date": "2026-11-02"}
    def pin(name):
        return hashlib.sha256((session / name).read_bytes()).hexdigest()
    case = {**identity, "directory": "session", "intake_sha256": pin("intake.json"),
            "manifest_sha256": [pin("future.json"), pin("options.json")]}
    plan = {"schema": "titan.fo.historical-coverage.v1", "expected": [identity], "cases": [case]}
    manifest = tmp_path / "coverage.json"
    manifest.write_text(json.dumps(plan), encoding="utf-8")
    report = json.loads(invoke(app, "historical-coverage", "--root", tmp_path,
                               "--manifest-sha256", hashlib.sha256(manifest.read_bytes()).hexdigest()))
    assert report["status"] == "DECLARED_COVERAGE_STRUCTURAL_ONLY"
    assert report["inspected_sessions"] == 1 and report["broker_orders_transmitted"] == 0
    plan["expected"].append({"underlying": "BANKNIFTY", "session_date": "2026-11-02"})
    manifest.write_text(json.dumps(plan), encoding="utf-8")
    report = json.loads(invoke(app, "historical-coverage", "--root", tmp_path,
                               "--manifest-sha256", hashlib.sha256(manifest.read_bytes()).hexdigest(), code=2))
    assert report["status"] == "INCOMPLETE_DECLARED_COVERAGE"
