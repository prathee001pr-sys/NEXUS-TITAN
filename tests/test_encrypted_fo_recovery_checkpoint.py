"""Authenticated encryption and original-scope replay, fabricated data only."""
import hashlib
from pathlib import Path
import runpy
import secrets

import pytest

from nexus_titan.operations import encrypted_fo_recovery_checkpoint as recovery
from nexus_titan.operations.isolated_atomic_execution_book import Stage55SyntheticBookBlocked

helper=runpy.run_path(str(Path(__file__).parent/"helpers/fo_synthetic_fixture.py"))
environment,opening,issue,execute,reopen=(helper[k] for k in
    ("environment","opening","issue","execute","reopen"))


def test_encrypted_roundtrip_preserves_hold_and_stop(tmp_path):
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    env["book"].set_local_synthetic_kill_switch(active=True,operation_id="stop")
    before=env["book"].snapshot_local_synthetic_portfolio()
    key=secrets.token_bytes(32)
    root=tmp_path/"encrypted"
    result=recovery.export_encrypted_checkpoint(env["book"],root,backup_key=key)
    path=root/"checkpoint.aesgcm"
    raw=path.read_bytes()
    assert set(p.name for p in root.iterdir())=={"checkpoint.aesgcm"}
    assert not raw.startswith(b"SQLite format 3")
    assert key not in raw and env["key"] not in raw
    assert result["checkpoint_sha256"]==hashlib.sha256(raw).hexdigest()
    report=recovery.rehearse_encrypted_checkpoint(reopen(env),path,backup_key=key,
                            expected_sha256=result["checkpoint_sha256"])
    assert report["backup_encrypted"] is True
    assert report["journal_tip"]==before.journal_tip
    assert report["reserved_paise"]==before.reserved_cents
    assert report["kill_switch_active"] is True
    assert report["active_ledger_replaced"] is report["new_ledger_authorized"] is False
    assert env["book"].snapshot_local_synthetic_portfolio()==before


def test_wrong_key_and_rehashed_ciphertext_rejected(tmp_path):
    env=environment(tmp_path)
    key=secrets.token_bytes(32)
    result=recovery.export_encrypted_checkpoint(env["book"],tmp_path/"encrypted",backup_key=key)
    path=tmp_path/"encrypted"/"checkpoint.aesgcm"
    with pytest.raises(Stage55SyntheticBookBlocked,match="authentication failed"):
        recovery.rehearse_encrypted_checkpoint(env["book"],path,backup_key=secrets.token_bytes(32),
                              expected_sha256=result["checkpoint_sha256"])
    raw=path.read_bytes()
    path.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
    with pytest.raises(Stage55SyntheticBookBlocked,match="digest mismatch"):
        recovery.rehearse_encrypted_checkpoint(env["book"],path,backup_key=key,
                              expected_sha256=result["checkpoint_sha256"])
    with pytest.raises(Stage55SyntheticBookBlocked,match="authentication failed"):
        recovery.rehearse_encrypted_checkpoint(env["book"],path,backup_key=key,
                              expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def test_nonce_changes_for_same_snapshot(tmp_path):
    env=environment(tmp_path)
    key=secrets.token_bytes(32)
    for n in ("a","b"):
        recovery.export_encrypted_checkpoint(env["book"],tmp_path/n,backup_key=key)
    a,b=[(tmp_path/n/"checkpoint.aesgcm").read_bytes() for n in ("a","b")]
    offset=len(recovery.MAGIC)
    assert a[offset:offset+12]!=b[offset:offset+12]


def test_other_scope_rejected_with_same_backup_key(tmp_path):
    env=environment(tmp_path/"one")
    other=environment(tmp_path/"two")
    key=secrets.token_bytes(32)
    result=recovery.export_encrypted_checkpoint(env["book"],tmp_path/"encrypted",backup_key=key)
    with pytest.raises(Stage55SyntheticBookBlocked,match="authentication failed"):
        recovery.rehearse_encrypted_checkpoint(other["book"],tmp_path/"encrypted"/"checkpoint.aesgcm",
                              backup_key=key,expected_sha256=result["checkpoint_sha256"])


@pytest.mark.parametrize("key",[None,b"",b"x"*31,b"x"*33,bytearray(32),"x"*32])
def test_invalid_key_blocks_before_output(tmp_path,key):
    env=environment(tmp_path)
    with pytest.raises(Stage55SyntheticBookBlocked,match="32-byte"):
        recovery.export_encrypted_checkpoint(env["book"],tmp_path/"encrypted",backup_key=key)
    assert not (tmp_path/"encrypted").exists()


def test_existing_output_not_overwritten(tmp_path):
    env=environment(tmp_path)
    root=tmp_path/"encrypted"
    key=secrets.token_bytes(32)
    recovery.export_encrypted_checkpoint(env["book"],root,backup_key=key)
    before=(root/"checkpoint.aesgcm").read_bytes()
    with pytest.raises(Stage55SyntheticBookBlocked):
        recovery.export_encrypted_checkpoint(env["book"],root,backup_key=key)
    assert (root/"checkpoint.aesgcm").read_bytes()==before
