"""Optional AES-256-GCM checkpoint envelope for the selected offline ledger.

The host supplies an independent high-entropy 32-byte backup key. No key
storage, password derivation, automatic restore or trading permissions.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
import sqlite3
import tempfile

from nexus_titan.data.bounded_source import read_bounded_regular_file
from nexus_titan.operations.isolated_atomic_execution_book import Stage55SyntheticBookBlocked
from nexus_titan.operations import selected_fo_recovery_checkpoint as base

MAGIC=b"TITAN-FO-CHECKPOINT-AES256GCM-V1\0"
NONCE_BYTES=12
TAG_BYTES=16


def _cipher(key):
    if type(key) is not bytes or len(key)!=32:
        raise Stage55SyntheticBookBlocked("Independent 32-byte backup key required")
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.exceptions import InvalidTag
    except ImportError as exc:
        raise Stage55SyntheticBookBlocked("Optional recovery dependency unavailable") from exc
    return AESGCM(key),InvalidTag


def _aad(book):
    # The scope is already bound to the original canonical database path.
    return MAGIC+book._scope.encode("ascii")


def _encrypted_report(state,raw,*,status):
    report=base._report(state,hashlib.sha256(raw).hexdigest(),len(raw),status=status)
    report.update(schema="titan.fo.encrypted-recovery-checkpoint.v1",
                  backup_encrypted=True,encryption="AES-256-GCM",
                  independent_key_custody_verified=False,
                  plaintext_temporary_storage_used=True)
    return report


def export_encrypted_checkpoint(book,output:Path,*,backup_key):
    base._book(book)
    base._output_path(output)
    cipher,_=_cipher(backup_key)
    try:
        raw,state=base._capture_checkpoint(book)
        nonce=os.urandom(NONCE_BYTES)
        envelope=MAGIC+nonce+cipher.encrypt(nonce,raw,_aad(book))
        base._publish_checkpoint(output,"checkpoint.aesgcm",envelope)
        return _encrypted_report(state,envelope,status="PRIVATE_ENCRYPTED_CHECKPOINT_CREATED")
    except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError) as exc:
        if isinstance(exc,Stage55SyntheticBookBlocked):
            raise
        raise Stage55SyntheticBookBlocked("Encrypted checkpoint creation failed") from exc


def rehearse_encrypted_checkpoint(book,checkpoint:Path,*,backup_key,expected_sha256):
    base._book(book)
    cipher,invalid_tag=_cipher(backup_key)
    if (type(expected_sha256) is not str or not base.SHA.fullmatch(expected_sha256)
            or not isinstance(checkpoint,Path)
            or any(p.is_symlink() for p in (checkpoint,*checkpoint.parents))):
        raise Stage55SyntheticBookBlocked("Explicit nonlinked encrypted checkpoint and digest required")
    try:
        overhead=len(MAGIC)+NONCE_BYTES+TAG_BYTES
        envelope=read_bounded_regular_file(checkpoint,base.MAX_BACKUP_BYTES+overhead)
        if not hmac.compare_digest(hashlib.sha256(envelope).hexdigest(),expected_sha256):
            raise Stage55SyntheticBookBlocked("Encrypted checkpoint digest mismatch")
        if not envelope.startswith(MAGIC) or len(envelope)<=overhead:
            raise Stage55SyntheticBookBlocked("Unsupported encrypted checkpoint format")
        nonce=envelope[len(MAGIC):len(MAGIC)+NONCE_BYTES]
        ciphertext=envelope[len(MAGIC)+NONCE_BYTES:]
        try:
            raw=cipher.decrypt(nonce,ciphertext,_aad(book))
        except invalid_tag as exc:
            raise Stage55SyntheticBookBlocked("Encrypted checkpoint authentication failed") from exc
        if not 1<=len(raw)<=base.MAX_BACKUP_BYTES:
            raise Stage55SyntheticBookBlocked("Decrypted checkpoint budget exceeded")
        with tempfile.TemporaryDirectory(prefix="titan-fo-encrypted-rehearsal-") as tmp:
            path=Path(tmp)/"checkpoint.sqlite"
            path.write_bytes(raw)
            state=base._read_copy(book,path)
        return _encrypted_report(state,envelope,status="READ_ONLY_ENCRYPTED_RECOVERY_REHEARSED")
    except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError) as exc:
        if isinstance(exc,Stage55SyntheticBookBlocked):
            raise
        raise Stage55SyntheticBookBlocked("Encrypted recovery rehearsal failed") from exc
