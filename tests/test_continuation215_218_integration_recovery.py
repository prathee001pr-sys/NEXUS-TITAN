"""Continuations 215–218: bounded integration and recovery regressions."""
from dataclasses import replace
from itertools import repeat
from pathlib import Path
import os
import runpy

import pytest

from nexus_titan.data.stage220_offline_progress_no_go import evaluate_offline_progress_no_go
from nexus_titan.data.stage217_progress_journal import make_progress_event,audit_progress_journal
from nexus_titan.data.stage218_dashboard_projection import project_offline_progress
from nexus_titan.data.stage219_progress_backup import load_local_progress_snapshot,save_local_progress_snapshot
from nexus_titan.intelligence.specialist_roles import SpecialistEvidence,adapt_specialist_evidence
from nexus_titan.operations.stage122_verified_recovery import snapshot_guardian_ledger,verify_guardian_backup,stage_guardian_restore
from nexus_titan.data.stage210_execution_no_go_gate import evaluate_execution_no_go_gate

ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture
def progress():
    return runpy.run_path(str(ROOT/"tests/test_stage216_220_batch.py"))


@pytest.mark.parametrize("section,field,value",[
    ("intake","stage_number",215.0),
    ("intake","github_source_independently_verified",0),
    ("intake","tests_independently_verified",0),
    ("intake","production_or_live_authorized",0),
    ("journal","event_count",True),
    ("journal","authoritative_git_verification",0),
    ("journal","live_trading_authorized",0),
])
def test_progress_receipt_rejects_numeric_equality_alias(progress,tmp_path,section,field,value):
    ctx=progress["sample_context"](tmp_path)
    ctx[section]=replace(ctx[section],**{field:value})
    r=evaluate_offline_progress_no_go(**ctx)
    assert not r.eligible_for_local_read_only_progress_review and not r.live_trading_authorized


def test_unsubmitted_ci_state_cannot_pass_final_review(progress,tmp_path):
    ctx=progress["sample_context"](tmp_path)
    event=make_progress_event(sequence=1,stage_number=215,state="SUBMITTED_UNVERIFIED",
        evidence_sha256=ctx["intake"].evidence_sha256,previous_event_sha256="0"*64)
    ctx["events"]=(event,)
    ctx["journal"]=audit_progress_journal(ctx["events"])
    ctx["dashboard"]=project_offline_progress(ctx["events"])
    ctx["backup_path"]=tmp_path/"submitted.json"
    assert save_local_progress_snapshot(ctx["dashboard"],ctx["backup_path"]).accepted
    assert not evaluate_offline_progress_no_go(**ctx).eligible_for_local_read_only_progress_review


def lane(role="MOMENTUM",ref="feed:a"):
    return SpecialistEvidence(role,"BUY","synthetic evidence",ref,"reverse direction")


def test_infinite_specialist_input_is_bounded():
    with pytest.raises(ValueError,match="bounded"):
        adapt_specialist_evidence(repeat(lane()))


@pytest.mark.parametrize("bad",[None,{},object()])
def test_untyped_specialist_evidence_rejected(bad):
    with pytest.raises(ValueError,match="typed"):
        adapt_specialist_evidence([bad])


@pytest.mark.parametrize("alias",[" FEED:A ","Feed:A"])
def test_source_alias_is_not_independent(alias):
    with pytest.raises(ValueError,match="independent"):
        adapt_specialist_evidence([lane(),lane("TREND_REGIME",alias)])


@pytest.mark.parametrize("field,value",[("action",[]),("evidence_ref","x"*1025),("reason","bad\x00text")])
def test_specialist_constructor_rejects_malformed_input(field,value):
    with pytest.raises(ValueError):
        replace(lane(),**{field:value})


@pytest.fixture
def ledger():
    return runpy.run_path(str(ROOT/"tests/test_stage122_verified_recovery.py"))["ledger"]


def test_guardian_backup_rejects_symlink_ancestor(ledger,tmp_path):
    actual=tmp_path/"actual"
    actual.mkdir()
    source=ledger(actual)
    link=tmp_path/"alias"
    link.symlink_to(actual,target_is_directory=True)
    with pytest.raises(PermissionError):
        snapshot_guardian_ledger(link/source.name,tmp_path/"backup.sqlite")


@pytest.mark.parametrize("suffix",["-wal","-shm","-journal"])
def test_guardian_restore_rejects_preexisting_sidecar(ledger,tmp_path,suffix):
    snap=snapshot_guardian_ledger(ledger(tmp_path),tmp_path/"backup.sqlite")
    target=tmp_path/"restore.sqlite"
    sidecar=Path(str(target)+suffix)
    sidecar.write_bytes(b"unrelated")
    with pytest.raises(PermissionError,match="sidecar"):
        stage_guardian_restore(snap.path,target,snap.sha256)
    assert not target.exists() and sidecar.read_bytes()==b"unrelated"


def test_guardian_verification_rejects_hardlinked_backup(ledger,tmp_path):
    snap=snapshot_guardian_ledger(ledger(tmp_path),tmp_path/"backup.sqlite")
    alias=tmp_path/"alias.sqlite"
    os.link(snap.path,alias)
    with pytest.raises(PermissionError,match="single filesystem link"):
        verify_guardian_backup(alias,snap.sha256)


def test_deeply_nested_progress_snapshot_is_rejected(tmp_path):
    p=tmp_path/"deep.json"
    p.write_text("["*3000+"0"+"]"*3000)
    p.chmod(0o600)
    restored,r=load_local_progress_snapshot(p)
    assert restored is None and not r.accepted


@pytest.mark.parametrize("section,field,value",[
    ("depth","bid_quantity",300.0),
    ("fill","requested_quantity",150.0),
    ("fill","unfilled_quantity",False),
    ("fees","stt",0),
    ("capacity","scenario_count",2.0),
])
def test_execution_replay_rejects_numeric_aliases(section,field,value):
    h=runpy.run_path(str(ROOT/"tests/test_stage206_210_batch.py"))
    a=h["all_valid"]()
    a[section]=replace(a[section],**{field:value})
    r=evaluate_execution_no_go_gate(**a)
    assert not r.eligible_for_internal_synthetic_execution_review
    assert not r.live_trading_authorized
