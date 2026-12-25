"""Build the self-contained Indian F&O research zipapp from its reviewed source files."""
from __future__ import annotations

import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from textwrap import wrap
from zipfile import ZipFile, ZipInfo
import zlib

ROOT = Path(__file__).resolve().parents[1]
MODULES = {
    "scripts": ("fo_runner", "run_fo_agent_study", "run_fo_session_calibration", "run_fo_cross_batch_calibration", "research_fo_contract_minutes", "prepare_fo_intake", "audit_fo_session_pair", "screen_fo_vendor_sample",
                "screen_fo_vendor_rows", "compare_fo_reference", "compare_prepared_fo_reference", "compare_fo_reference_batch", "inspect_fo_forward_progress", "inspect_fo_historical_coverage", "inspect_fo_cross_batch_coverage", "review_fo_weakness_hypotheses", "inspect_fo_research_memory",
                "run_fo_local_intake", "run_stage26_fo_bundle_preflight", "run_stage44_historical_fo_catalog",
                "verify_prepared_fo_replay", "verify_fo_replay_batch", "verify_fo_cash_sequence", "reconcile_fo_forward_replay"),
    "src/nexus_titan": ("__init__",),
    "src/nexus_titan/ai_agents": ("__init__", "agent_system"),
    "src/nexus_titan/core": ("__init__", "config"),
    "src/nexus_titan/cost": ("__init__", "charges"),
    "src/nexus_titan/data": ("__init__", "bounded_source", "fo_pilot", "canonical", "fo_manifest", "provenance", "fo_prepare_intake",
                            "fo_session_pair_audit", "fo_vendor_row_screen", "fo_vendor_sample_screen",
                            "historical_fo_bundle", "historical_fo_catalog", "instrument_master", "ohlcv",
                            "option_chain_history", "option_chain_ingest", "quality", "sessions",
                            "stage59_futures_history", "stage71_fo_asof_alignment",
                            "stage201_fo_catalog_inventory", "stage202_fo_contract_master_review"),
    "src/nexus_titan/derivatives": ("__init__", "chain_and_settlement", "chain_integrity", "options_engine"),
    "src/nexus_titan/research": ("__init__", "fo_quote_replay", "indicators", "fo_agent_study", "fo_regime_review", "fo_pilot", "backtest", "v6_strategies", "stage60_purged_oos", "stage61_evidence_scorecard"),
    "src/nexus_titan/self_improvement": ("engine",),
    "src/nexus_titan/risk": ("__init__", "authoritative_risk", "portfolio_risk"),
    "src/nexus_titan/simulation": ("__init__", "options_order_reconciliation", "options_research_execution",
                                   "stage58_execution_stress"),
    "src/nexus_titan/virtual": ("__init__", "durable_store", "microstructure", "order_manager"),
}
SAMPLE = ("intake.json", "future.json", "future/future.csv", "options.json", "options/chain_0.csv",
          "options/chain_1.csv", "replay.json", "depth.json")


def build(output: Path) -> str:
    if output.suffix != ".pyz":
        raise ValueError("A .pyz output path is required")
    output.parent.mkdir(parents=True, exist_ok=True)
    paths = [f"{folder}/{name}.py" for folder, names in MODULES.items() for name in names]
    paths.extend("examples/fo_quote_replay/" + name for name in SAMPLE)
    members = {"__main__.py": b"from scripts.fo_runner import main\nraise SystemExit(main())\n",
               "scripts/__init__.py": b"",
               "nexus_titan/self_improvement/__init__.py": b"# Offline memory storage only.\n"}
    for path in paths:
        members[path.removeprefix("src/")] = (ROOT / path).read_bytes()
    # Fixed member order, timestamp, modes and storage produce identical bytes
    # across supported Python versions. Publish only a completed archive.
    with NamedTemporaryFile(dir=output.parent, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        with ZipFile(temp_path, "w") as archive:
            for name, data in sorted(members.items()):
                entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, data)
        digest = sha256(temp_path.read_bytes()).hexdigest()
        temp_path.replace(output)
    finally:
        temp_path.unlink(missing_ok=True)
    return digest


def write_notebook(app: Path, output: Path):
    """Embed the exact built app so a fresh notebook can run offline."""
    if output.suffix != ".ipynb":
        raise ValueError("An .ipynb output path is required")
    payload = app.read_bytes()
    digest = sha256(payload).hexdigest()
    encoded = base64.b64encode(zlib.compress(payload, level=9)).decode("ascii")
    setup = (
        "import base64, hashlib, subprocess, sys, tempfile, zlib\n"
        "from pathlib import Path\n\n"
        "if sys.version_info < (3, 11):\n"
        "    raise RuntimeError('Python 3.11 or newer is required')\n"
        "packed = (\n" + "".join(f'    "{line}"\n' for line in wrap(encoded, 100)) + ")\n"
        "payload = zlib.decompress(base64.b64decode(packed, validate=True))\n"
        f"if hashlib.sha256(payload).hexdigest() != '{digest}':\n"
        "    raise ValueError('Bundled runner checksum mismatch')\n"
        "titan_session = tempfile.TemporaryDirectory(prefix='titan-fo-notebook-')\n"
        "runner = Path(titan_session.name) / 'nexus_titan_fo.pyz'\n"
        "runner.write_bytes(payload)\n"
        "print('Offline F&O runner ready.')"
    )
    cells = [
        {"id": "intro", "cell_type": "markdown", "metadata": {}, "source": [
            "# NEXUS TITAN · Indian F&O research\n",
            "Kaggle par **Run All** dabayein. Pehli cell bundled runner kholti hai. ",
            "Agli cell fabricated NIFTY call ka replay dikhati hai. ",
            "Is demo ke liye internet, pip install aur broker login ki zaroorat nahi hai."
        ]},
        {"id": "setup", "cell_type": "code", "execution_count": None, "outputs": [],
         "metadata": {"jupyter": {"source_hidden": True}}, "source": setup.splitlines(keepends=True)},
        {"id": "replay", "cell_type": "code", "execution_count": None, "outputs": [],
         "metadata": {}, "source": [
             "import json\n",
             "def titan_result(*args):\n",
             "    result = subprocess.run([sys.executable, '-I', '-S', str(runner), *args],\n",
             "                            stdin=subprocess.DEVNULL, capture_output=True,\n",
             "                            text=True, timeout=120, check=False)\n",
             "    return result.returncode, result.stdout\n",
             "\n",
             "def titan(*args):\n",
             "    code, output = titan_result(*args)\n",
             "    if code != 0 and not (args and args[0] in ('sequence', 'compare-reference', 'compare-prepared-reference', 'compare-reference-batch', 'forward-progress') and code == 3):\n",
             "        raise RuntimeError('Offline command blocked; use titan_result for its status')\n",
             "    return output\n",
             "\n",
             "print(titan('demo'), end='')\n",
             "evidence = json.loads(titan('demo', '--json'))"
         ]},
        {"id": "evidence", "cell_type": "markdown", "metadata": {}, "source": [
            "Poora replay dekhne ke liye nayi cell mein `evidence['quote_replay']` run karein. ",
            "Private data aur prepared inputs ke liye `print(titan('intake', '--help'))` run karein. ",
            "Demo ka P&L sirf is fabricated trade ka result hai."
        ]},
    ]
    cells.extend([
        {"id":"historical-help","cell_type":"markdown","metadata":{},"source":[
            "### Historical research pilot\n",
            "Set RUN_HISTORY to True for the published research samples. Enable Kaggle Internet for the first download. ",
            "On a private Kaggle dataset you can instead point data_dir at existing pinned files and turn FETCH off. ",
            "Parquet profiles require pyarrow. Keep market data and notebook outputs private."]},
        {"id":"historical-run","cell_type":"code","execution_count":None,"outputs":[],"metadata":{},"source":[
            "RUN_HISTORY = False\n","FETCH = True\n",
            "base = Path('/kaggle/working') if Path('/kaggle/working').is_dir() else Path.cwd()\n",
            "data_dir = base / 'titan-private-inputs'\n",
            "if RUN_HISTORY:\n",
            "    for profile, filename in [('nse-trades','official-trades.zip'),('NIFTY','NIFTY.parquet'),('BANKNIFTY','BANKNIFTY.parquet')]:\n",
            "        args = [sys.executable, '-I', str(runner), 'contract-minutes', '--profile', profile, '--input', str(data_dir/filename), '--memory', str(base/'titan-private-research.sqlite')]\n",
            "        run = subprocess.run(args + (['--fetch'] if FETCH else []), capture_output=True, text=True)\n",
            "        if run.returncode: raise RuntimeError(run.stdout or run.stderr)\n",
            "        result = json.loads(run.stdout)\n",
            "        print(profile, json.dumps(result['markets'], indent=2))\n",
            "        (base/(profile+'-research.json')).write_text(run.stdout)\n",
        ]},
    ])
    cells.append({"id": "agent-study", "cell_type": "code", "execution_count": None, "outputs": [],
                  "metadata": {}, "source": [
                      "# Use privately mounted, pinned January option files after the historical cell.\n",
                      "RUN_AGENT_STUDY = False\n",
                      "if RUN_AGENT_STUDY:\n",
                      "    for market in ('NIFTY', 'BANKNIFTY'):\n",
                      "        for phase in ('fit', 'validate', 'audit'):\n",
                      "            args = [sys.executable, '-I', str(runner), 'agent-study', '--profile', market, '--phase', phase, '--input', str(data_dir/(market+'.parquet')), '--memory', str(base/'titan-private-research.sqlite')]\n",
                      "            report = json.loads(subprocess.check_output(args, text=True, timeout=240))\n",
                      "            print(market, phase, report.get('disposition', ''), report.get('comparison', report.get('fit')), 'prior runs', report['prior_scored_runs_in_this_store'])\n"]})
    notebook = {"nbformat": 4, "nbformat_minor": 5, "metadata": {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python"},
    }, "cells": cells}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(notebook, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=ROOT / "dist" / "nexus_titan_fo.pyz")
    p.add_argument("--notebook", type=Path, help="also write a self-contained Kaggle/Jupyter notebook")
    args = p.parse_args()
    print(f"{build(args.output)}  {args.output}")
    if args.notebook:
        write_notebook(args.output, args.notebook)


if __name__ == "__main__":
    main()
