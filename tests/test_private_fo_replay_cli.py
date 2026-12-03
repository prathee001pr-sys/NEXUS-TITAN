"""Actual private preparation CLI -> isolated replay, fabricated inputs only."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

ROOT=Path(__file__).resolve().parents[1]
inputs=runpy.run_path(str(Path(__file__).parent/"test_fo_prepare_intake.py"))["inputs"]


def command(tmp_path,*,wide=False):
    a=inputs()
    if wide:
        a["options"]=a["options"].replace(b",5,5.5,5,",b",5,6,5,")
    else:
        a["options"]=a["options"].replace(b",100,200\n",b",500,500\n")
    args=[sys.executable,str(ROOT/"scripts/prepare_fo_intake.py")]
    for flag,key in (("futures","futures"),("options","options"),("master","master"),
                     ("futures-map","futures_mapping"),("options-map","options_mapping"),("plan","plan")):
        path=tmp_path/flag
        value=a[key]
        path.write_bytes(value if type(value) is bytes else json.dumps(value).encode())
        args.extend(("--"+flag,str(path)))
    output=tmp_path/"prepared"
    args.extend(("--date",a["session_date"].isoformat(),"--underlying",a["underlying"],
                 "--output",str(output)))
    return args,output


def invoke(args):
    completed=subprocess.run(args,cwd=ROOT,capture_output=True,text=True,timeout=30,check=False)
    return completed.returncode,json.loads(completed.stdout)


def test_single_command_replays_verified_private_bundle(tmp_path):
    args,output=command(tmp_path)
    code,result=invoke(args+["--verify-replay"])
    assert code==0 and result["status"]=="OFFLINE_RESEARCH_REPLAY_ONLY"
    digest=hashlib.sha256((output/"preparation-evidence.json").read_bytes()).hexdigest()
    assert result["preparation_evidence_sha256"]==digest
    replay=result["verified_replay"]["quote_replay"]
    assert replay["status"]=="POSITION_CLOSED"
    assert replay["broker_orders_transmitted"]==0
    assert result["live_trading_authorized"] is result["paper_order_authorized"] is False


def test_prepare_only_still_supported_and_no_overwrite(tmp_path):
    args,output=command(tmp_path)
    code,result=invoke(args)
    assert code==0 and result["status"]=="PREPARED_UNVERIFIED_RESEARCH_ONLY"
    assert "verified_replay" not in result
    before=(output/"preparation-evidence.json").read_bytes()
    code,result=invoke(args+["--verify-replay"])
    assert code==2 and result["status"]=="BLOCKED"
    assert (output/"preparation-evidence.json").read_bytes()==before


def test_replay_failure_does_not_claim_success(tmp_path):
    args,output=command(tmp_path,wide=True)
    code,result=invoke(args+["--verify-replay"])
    assert code==2 and result["status"]=="BLOCKED"
    assert result["preparation_evidence_sha256"]==hashlib.sha256(
        (output/"preparation-evidence.json").read_bytes()).hexdigest()
    assert result["live_trading_authorized"] is False


def test_linked_private_input_rejected_before_output(tmp_path):
    args,output=command(tmp_path)
    path=tmp_path/"futures"
    actual=tmp_path/"original-futures"
    path.rename(actual)
    try:
        path.symlink_to(actual)
    except (OSError,NotImplementedError):
        pytest.skip("symlinks unavailable")
    code,result=invoke(args+["--verify-replay"])
    assert code==2 and result["status"]=="BLOCKED" and not output.exists()
