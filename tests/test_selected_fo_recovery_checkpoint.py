"""Actual SQLite backup and original-scope recovery rehearsal; fabricated only."""
from contextlib import closing
import hashlib
from pathlib import Path
import runpy
import sqlite3

import pytest

from nexus_titan.operations import selected_fo_recovery_checkpoint as recovery
from nexus_titan.operations.isolated_atomic_execution_book import Stage55SyntheticBookBlocked

helper=runpy.run_path(str(Path(__file__).parent/"helpers/fo_synthetic_fixture.py"))
environment,opening,issue,execute,reopen=(helper[k] for k in
    ("environment","opening","issue","execute","reopen"))


def test_checkpoint_preserves_signed_hold_and_stop(tmp_path):
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    env["book"].set_local_synthetic_kill_switch(active=True,operation_id="stop")
    before=env["book"].snapshot_local_synthetic_portfolio()
    root=tmp_path/"backup"
    receipt=recovery.export_checkpoint(env["book"],root)
    path=root/"checkpoint.sqlite"
    assert receipt["checkpoint_sha256"]==hashlib.sha256(path.read_bytes()).hexdigest()
    assert receipt["reserved_paise"]==before.reserved_cents>0
    assert receipt["kill_switch_active"] is True
    assert receipt["risk_revision"]==before.risk_revision
    result=recovery.rehearse_checkpoint(reopen(env),path,expected_sha256=receipt["checkpoint_sha256"])
    assert result["journal_tip"]==before.journal_tip
    assert result["cash_paise"]==before.cash_cents
    assert result["active_ledger_replaced"] is result["new_ledger_authorized"] is False
    assert env["book"].snapshot_local_synthetic_portfolio()==before
    assert env["key"] not in path.read_bytes()


def test_old_checkpoint_never_claims_current_balance(tmp_path):
    env=environment(tmp_path)
    root=tmp_path/"backup"
    receipt=recovery.export_checkpoint(env["book"],root)
    op=opening(env)
    execute(env,op,issue(env,op))
    result=recovery.rehearse_checkpoint(env["book"],root/"checkpoint.sqlite",
                                       expected_sha256=receipt["checkpoint_sha256"])
    assert result["journal_revision"]==0 and result["reserved_paise"]==0
    assert env["book"].snapshot_local_synthetic_portfolio().journal_revision==1


def test_existing_directory_never_overwritten(tmp_path):
    env=environment(tmp_path)
    root=tmp_path/"backup"
    root.mkdir()
    path=root/"checkpoint.sqlite"
    path.write_bytes(b"existing")
    with pytest.raises(Stage55SyntheticBookBlocked):
        recovery.export_checkpoint(env["book"],root)
    assert path.read_bytes()==b"existing"


def test_changed_checkpoint_digest_denied(tmp_path):
    env=environment(tmp_path)
    root=tmp_path/"backup"
    receipt=recovery.export_checkpoint(env["book"],root)
    path=root/"checkpoint.sqlite"
    path.write_bytes(path.read_bytes()+b"changed")
    with pytest.raises(Stage55SyntheticBookBlocked,match="digest mismatch"):
        recovery.rehearse_checkpoint(env["book"],path,expected_sha256=receipt["checkpoint_sha256"])


def test_rehashed_damaged_journal_denied(tmp_path):
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    root=tmp_path/"backup"
    recovery.export_checkpoint(env["book"],root)
    path=root/"checkpoint.sqlite"
    with closing(sqlite3.connect(path)) as db,db:
        db.execute("DELETE FROM execution_fo_permits")
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(Stage55SyntheticBookBlocked):
        recovery.rehearse_checkpoint(env["book"],path,expected_sha256=digest)


def test_other_original_scope_cannot_verify_checkpoint(tmp_path):
    env=environment(tmp_path/"one")
    other=environment(tmp_path/"two")
    root=tmp_path/"backup"
    receipt=recovery.export_checkpoint(env["book"],root)
    with pytest.raises(Stage55SyntheticBookBlocked):
        recovery.rehearse_checkpoint(other["book"],root/"checkpoint.sqlite",
                                      expected_sha256=receipt["checkpoint_sha256"])


def test_invalid_source_risk_state_blocks_export(tmp_path):
    env=environment(tmp_path)
    with closing(sqlite3.connect(env["path"])) as db,db:
        db.execute("UPDATE execution_local_risk SET risk_revision=100001")
    root=tmp_path/"backup"
    with pytest.raises(Stage55SyntheticBookBlocked):
        recovery.export_checkpoint(env["book"],root)
    assert not root.exists()


def test_page_budget_blocks_before_output(tmp_path,monkeypatch):
    env=environment(tmp_path)
    monkeypatch.setattr(recovery,"MAX_BACKUP_BYTES",512)
    root=tmp_path/"backup"
    with pytest.raises(Stage55SyntheticBookBlocked,match="page budget"):
        recovery.export_checkpoint(env["book"],root)
    assert not root.exists()


def test_missing_active_db_never_recreated_by_reads(tmp_path):
    env=environment(tmp_path)
    path=env["path"]
    path.unlink()
    assert not env["book"].inspect().local_integrity_verified
    with pytest.raises(Stage55SyntheticBookBlocked):
        env["book"].snapshot_local_synthetic_portfolio()
    with pytest.raises(Stage55SyntheticBookBlocked):
        recovery.export_checkpoint(env["book"],tmp_path/"backup")
    assert not path.exists()


def test_corrupted_risk_state_blocks_legacy_integrity_view(tmp_path):
    env=environment(tmp_path)
    with closing(sqlite3.connect(env["path"])) as db,db:
        db.execute("UPDATE execution_local_risk SET risk_revision=100001")
    result=env["book"].inspect()
    assert not result.local_integrity_verified
    assert result.cash_cents is None


def test_relative_path_does_not_follow_changed_working_directory(tmp_path,monkeypatch):
    from nexus_titan.operations.isolated_atomic_execution_book import Stage55IsolatedSyntheticExecutionBook
    monkeypatch.chdir(tmp_path)
    book=Stage55IsolatedSyntheticExecutionBook(db_path=Path("relative.sqlite"),
                                               account_id="relative",starting_cents=100000)
    elsewhere=tmp_path/"other"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert book.inspect().local_integrity_verified
    assert not (elsewhere/"relative.sqlite").exists()


def test_missing_stop_record_on_empty_signed_book_blocks_reopen(tmp_path):
    env=environment(tmp_path)
    env["book"].set_local_synthetic_kill_switch(active=True,operation_id="stop")
    with closing(sqlite3.connect(env["path"])) as db,db:
        db.execute("DELETE FROM execution_local_risk")
    with pytest.raises(Stage55SyntheticBookBlocked,match="manual recovery"):
        reopen(env)
    with closing(sqlite3.connect(env["path"])) as db:
        assert db.execute("SELECT COUNT(*) FROM execution_local_risk").fetchone()==(0,)


def test_process_exit_before_commit_preserves_signed_journal(tmp_path):
    import subprocess
    import sys
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    env["book"].set_local_synthetic_kill_switch(active=True,operation_id="stop")
    before=env["book"].snapshot_local_synthetic_portfolio()
    child=subprocess.run([sys.executable,"-c",
        "import os,sqlite3,sys; "
        "c=sqlite3.connect(sys.argv[1],isolation_level=None); "
        "c.execute('BEGIN IMMEDIATE'); "
        "c.execute('DELETE FROM execution_fo_permits'); "
        "c.execute('UPDATE execution_head SET reserved_cents=0'); "
        "c.execute('UPDATE execution_local_risk SET stopped=0'); "
        "os._exit(23)",str(env["path"])],capture_output=True,timeout=15)
    assert child.returncode==23
    assert reopen(env).snapshot_local_synthetic_portfolio()==before
