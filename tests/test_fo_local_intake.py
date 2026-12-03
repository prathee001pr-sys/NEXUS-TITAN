"""Actual file-to-alignment intake tests using fabricated historical inputs only."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

from scripts.run_fo_local_intake import run_local_intake

ROOT=Path(__file__).resolve().parents[1]


def _write(path,obj):
    path.write_text(json.dumps(obj,default=str),encoding="utf-8")


@pytest.fixture
def setup():
    def build(root,underlying="NIFTY",**kw):
        h=runpy.run_path(str(ROOT/"tests/test_stage71_fo_asof_alignment.py"))
        future,catalog=h["fixtures"](root,underlying,**kw)
        fc=h["contract"](underlying,"FUTURES")
        oc=h["contract"](underlying,"OPTIONS")
        p=catalog.partitions[0].preflight
        _write(root/"future.json",{"contract":asdict(fc),"declared_holidays":[],
            "declaration":{"dataset_id":future.dataset_id,"filename":"future.csv",
              "expected_sha256":future.file_sha256,"provider_reference":"test-only",
              "licence_reference":"unverified","calendar_reference":"unverified",
              "contract_reference":fc.source_reference,"expected_first":future.first_observed_at.isoformat(),
              "expected_last":future.last_observed_at.isoformat(),"interval_minutes":int(future.timeframe[:-1]),
              "dataset_class_claim":"SYNTHETIC_SMOKE_FIXTURE"}})
        files=[]
        for name,digest in p.source_file_sha256:
            ts=(root/"options"/name).read_text().splitlines()[1].split(",")[0]
            files.append({"filename":name,"observed_at":ts,"sha256":digest})
        _write(root/"options.json",{"contract":asdict(oc),"declared_holidays":[],
            "dataset_id":p.dataset_id,"underlying":underlying,"provider_reference":"test-only",
            "licence_reference":"unverified","calendar_reference":"unverified",
            "contract_reference":oc.source_reference,"declared_start":p.first_observed_at.isoformat(),
            "declared_end":p.last_observed_at.isoformat(),"snapshots":files,
            "dataset_class_claim":"SYNTHETIC_SMOKE_FIXTURE"})
        _write(root/"intake.json",{"schema":"titan.fo.local-intake.v1",
            "futures":{"directory":"future","manifest":"future.json"},
            "options":[{"directory":"options","manifest":"options.json"}]})
        return root
    return build


@pytest.mark.parametrize("underlying",["NIFTY","BANKNIFTY"])
def test_actual_intake_repeatable_no_mutation(tmp_path,setup,underlying):
    root=setup(tmp_path,underlying)
    before={p.relative_to(root):p.read_bytes() for p in root.rglob("*") if p.is_file()}
    r=run_local_intake(root)
    assert r==run_local_intake(root)
    assert r["status"]=="STRUCTURAL_QA_PASSED_ONLY" and r["underlying"]==underlying
    assert r["futures_bars"]==4 and r["option_snapshots"]==r["aligned_observations"]==2
    assert len(r["alignment_sha256"])==64
    assert r["broker_orders_transmitted"]==0
    assert all(r[k] is False for k in ("vendor_authenticated","licence_authenticated",
        "exchange_metadata_authenticated","market_coverage_verified","real_market_backtest_verified",
        "paper_order_authorized","strategy_promotion_authorized","live_trading_authorized"))
    assert before=={p.relative_to(root):p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("name",["future/future.csv","options/chain_0.csv"])
def test_tampered_source_blocks_entire_intake(tmp_path,setup,name):
    root=setup(tmp_path)
    p=root/name
    p.write_bytes(p.read_bytes()+b"tampered")
    with pytest.raises(ValueError):
        run_local_intake(root)


def test_future_lookahead_denied(tmp_path,setup):
    root=setup(tmp_path,future_interval=5,future_count=2,option_start_minute=1)
    with pytest.raises(ValueError,match="not completed"):
        run_local_intake(root)


@pytest.mark.parametrize("bad",["../outside.json","/tmp/escape.json","future.json"])
def test_bad_plan_path_or_schema(tmp_path,setup,bad):
    root=setup(tmp_path)
    with pytest.raises((ValueError,OSError)):
        run_local_intake(root,plan_name=bad)


def test_duplicate_json_keys_denied(tmp_path,setup):
    root=setup(tmp_path)
    p=root/"intake.json"
    p.write_text(p.read_text().replace('"schema":','"schema":"wrong","schema":',1))
    with pytest.raises(ValueError,match="duplicate"):
        run_local_intake(root)


def test_duplicate_partition_rejected(tmp_path,setup):
    root=setup(tmp_path)
    p=root/"intake.json"
    d=json.loads(p.read_text())
    d["options"]*=2
    _write(p,d)
    with pytest.raises(ValueError,match="duplicate"):
        run_local_intake(root)


def test_manifest_symlink_rejected(tmp_path,setup):
    root=setup(tmp_path/"actual")
    p=root/"intake.json"
    p.rename(root/"original.json")
    p.symlink_to(root/"original.json")
    with pytest.raises(ValueError):
        run_local_intake(root)


def test_cli_missing_data_is_explicit_block(tmp_path):
    p=subprocess.run([sys.executable,str(ROOT/"scripts/run_fo_local_intake.py"),
                      "--root",str(tmp_path)],capture_output=True,text=True,timeout=20)
    assert p.returncode==2
    d=json.loads(p.stdout)
    assert d["status"]=="BLOCKED" and d["live_trading_authorized"] is False


@pytest.mark.parametrize("underlying",["NIFTY","BANKNIFTY"])
def test_optional_oos_uses_same_inspected_futures_bytes(tmp_path,setup,underlying):
    root=setup(tmp_path,underlying,future_count=46)
    plain=run_local_intake(root)
    assert plain["directional_oos"] is None
    r=run_local_intake(root,directional_oos=True)
    assert r==run_local_intake(root,directional_oos=True)
    assert r["futures_sha256"]==plain["futures_sha256"]
    oos=r["directional_oos"]
    assert oos["scope"]=="FIXED_MA_DIRECTIONAL_OOS_NOT_FO_BACKTEST_PNL"
    assert oos["fold_count"]==3 and oos["candidate_labels"]==21
    assert oos["directional_predictions"]==0 and oos["hit_rate"] is None
    assert oos["sample_sufficient"] is False
    assert len(oos["evidence_sha256"])==64
    assert all(oos[k] is False for k in ("options_pnl_verified","actual_fills_verified",
        "strategy_promotion_authorized","live_trading_authorized"))
    assert r["aligned_observations"]==2 and r["real_market_backtest_verified"] is False


def test_oos_cannot_use_too_short_history(tmp_path,setup):
    root=setup(tmp_path)
    assert run_local_intake(root)["status"]=="STRUCTURAL_QA_PASSED_ONLY"
    with pytest.raises(ValueError,match="too short"):
        run_local_intake(root,directional_oos=True)


def test_oos_flag_is_exact_bool(tmp_path,setup):
    root=setup(tmp_path)
    with pytest.raises(ValueError,match="explicit boolean"):
        run_local_intake(root,directional_oos=1)


def test_actual_operator_cli_oos(tmp_path,setup):
    root=setup(tmp_path,future_count=46)
    p=subprocess.run([sys.executable,str(ROOT/"scripts/run_fo_local_intake.py"),
                      "--root",str(root),"--directional-oos"],
                      capture_output=True,text=True,timeout=30)
    assert p.returncode==0,p.stderr
    d=json.loads(p.stdout)
    assert d["directional_oos"]["fold_count"]==3 and d["broker_orders_transmitted"]==0


def test_directional_replay_records_missing_release_evidence(tmp_path,setup):
    root=setup(tmp_path,future_count=46)
    oos=run_local_intake(root,directional_oos=True)["directional_oos"]
    assert len(oos["replay_scorecard_sha256"])==64
    assert oos["profile"]=="diagnostic"
    assert all(x["status"]!="CONFLICT" for x in oos["replay_checks"])
    assert "NO_AUTHENTICATED_LICENSED_REAL_FO_DATA" in oos["mandatory_release_blockers"]
    assert "NO_INDEPENDENT_HUMAN_IDENTITY_OR_GLOBAL_RISK_VETO" in oos["mandatory_release_blockers"]
    assert oos["global_risk_veto_verified"] is False
    assert oos["execution_or_options_pnl_reconciled"] is False


@pytest.mark.parametrize("underlying",["NIFTY","BANKNIFTY"])
def test_full_session_predeclared_oos_profile(tmp_path,setup,underlying):
    root=setup(tmp_path,underlying,future_count=375)
    oos=run_local_intake(root,directional_oos=True,oos_profile="session")["directional_oos"]
    assert oos["profile"]=="session" and oos["fold_count"]==8
    assert oos["candidate_labels"]==232
    assert oos["configuration"]["minimum_oos_predictions"]==100
    assert oos["directional_predictions"]==0 and oos["sample_sufficient"] is False
    assert oos["strategy_promotion_authorized"] is False


@pytest.mark.parametrize("profile",["unknown",False,None])
def test_unknown_oos_profile_rejected(tmp_path,setup,profile):
    root=setup(tmp_path)
    with pytest.raises(ValueError,match="unknown predeclared"):
        run_local_intake(root,directional_oos=True,oos_profile=profile)


def test_session_profile_requires_explicit_opt_in_and_complete_grid(tmp_path,setup):
    root=setup(tmp_path,future_count=46)
    with pytest.raises(ValueError,match="explicit directional"):
        run_local_intake(root,oos_profile="session")
    with pytest.raises(ValueError,match="375 one-minute"):
        run_local_intake(root,directional_oos=True,oos_profile="session")


@pytest.mark.parametrize("relative",["future/future.csv","options/chain_0.csv"])
def test_mid_research_source_mutation_rejected(tmp_path,setup,monkeypatch,relative):
    import scripts.run_fo_local_intake as intake
    root=setup(tmp_path,future_count=46)
    original=intake.inspect_stage61_fo_evidence
    def changed(*a,**kw):
        score=original(*a,**kw)
        path=root/relative
        path.write_bytes(path.read_bytes()+b"changed")
        return score
    monkeypatch.setattr(intake,"inspect_stage61_fo_evidence",changed)
    with pytest.raises(ValueError,match="bytes changed"):
        intake.run_local_intake(root,directional_oos=True)


def test_session_profile_can_reach_sample_floor_without_changing_threshold(tmp_path,setup):
    root=setup(tmp_path,future_count=375)
    path=root/"future/future.csv"
    rows=path.read_text().splitlines()
    # Bounded fabricated rising prices, no claim about actual market direction.
    for i,row in enumerate(rows[1:]):
        fields=row.split(",")
        price=10000+5*i
        fields[6:10]=[f"{price//100}.{price%100:02d}"]*4
        rows[i+1]=",".join(fields)
    path.write_text("\n".join(rows)+"\n")
    manifest=root/"future.json"
    obj=json.loads(manifest.read_text())
    obj["declaration"]["expected_sha256"]=hashlib.sha256(path.read_bytes()).hexdigest()
    _write(manifest,obj)
    r=run_local_intake(root,directional_oos=True,oos_profile="session")
    oos=r["directional_oos"]
    assert oos["directional_predictions"]==232
    assert oos["correct_directions"]==232
    assert oos["sample_sufficient"] is True
    assert oos["verdict"]=="EXPLORATORY_SAMPLE_ONLY"
    assert oos["global_risk_veto_verified"] is False
    assert r["real_market_backtest_verified"] is False
    assert r["live_trading_authorized"] is False
