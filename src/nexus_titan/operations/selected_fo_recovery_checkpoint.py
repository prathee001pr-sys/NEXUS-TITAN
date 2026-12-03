"""Private selected-account backup and read-only recovery rehearsal.

The original book binds signatures to its original database path. A copied
file is NOT a new active ledger. Never rebind it or export the signing key.
Only cooperative local recovery integrity is reviewed here.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import hmac
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time

from nexus_titan.data.bounded_source import read_bounded_regular_file
from nexus_titan.operations.isolated_atomic_execution_book import (
    Stage55IsolatedSyntheticExecutionBook,Stage55SyntheticBookBlocked,
)

MAX_BACKUP_BYTES=32*1024*1024
SHA=re.compile(r"[0-9a-f]{64}")


def _book(book):
    if (type(book) is not Stage55IsolatedSyntheticExecutionBook
            or book.selected_fo_boundary_sha256 is None):
        raise Stage55SyntheticBookBlocked("Explicit selected signed book required")


def _size(conn):
    page=conn.execute("PRAGMA page_size").fetchone()[0]
    count=conn.execute("PRAGMA page_count").fetchone()[0]
    if (type(page) is not int or type(count) is not int or page<512 or count<1
            or page*count>MAX_BACKUP_BYTES):
        raise Stage55SyntheticBookBlocked("Recovery checkpoint page budget exceeded")


def _state(book,conn):
    _size(conn)
    derived=book._replay_checked(conn)
    risk=conn.execute(
        "SELECT scope_sha,stopped,risk_revision FROM execution_local_risk WHERE singleton=1"
    ).fetchone()
    if (risk is None or risk[0]!=book._scope or type(risk[1]) is not int
            or risk[1] not in (0,1) or type(risk[2]) is not int
            or not 0<=risk[2]<=100000):
        raise Stage55SyntheticBookBlocked("Recovery checkpoint risk state invalid")
    return derived,risk


def _read_copy(book,path):
    # The copy has no sidecar files. Use only an isolated local read-only URI.
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True,
                                 timeout=5,isolation_level=None)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        deadline=time.monotonic()+15
        conn.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
        _size(conn)
        if conn.execute("PRAGMA quick_check(1)").fetchall()!=[("ok",)]:
            raise Stage55SyntheticBookBlocked("Recovery checkpoint SQLite check failed")
        conn.execute("BEGIN")
        state=_state(book,conn)
        conn.commit()
        return state


def _report(state,digest,size,*,status):
    derived,risk=state
    _,cash,reserved,_,_,revision,tip=derived
    return {
        "schema":"titan.fo.selected-recovery-checkpoint.v1","status":status,
        "checkpoint_sha256":digest,"checkpoint_bytes":size,
        "journal_revision":revision,"journal_tip":tip,
        "cash_paise":cash,"reserved_paise":reserved,"available_paise":cash-reserved,
        "kill_switch_active":bool(risk[1]),"risk_revision":risk[2],
        "original_scope_replayed":True,"active_ledger_replaced":False,
        "new_ledger_authorized":False,"backup_encrypted":False,
        "global_risk_veto_verified":False,"actual_host_crash_recovered":False,
        "paper_order_authorized":False,"live_trading_authorized":False,
        "broker_orders_transmitted":0,
    }


def export_checkpoint(book,output:Path):
    """Create one exclusive private directory and return its retained digest.

    SQLite backup includes committed WAL state; copy is verified against the
    same read transaction before publication. No automatic restoration.
    """
    _book(book)
    if (not isinstance(output,Path) or output.exists() or output.is_symlink()
            or any(p.is_symlink() for p in output.parents)
            or not output.parent.is_dir()):
        raise Stage55SyntheticBookBlocked("New nonlinked private checkpoint directory required")
    try:
        with tempfile.TemporaryDirectory(prefix="titan-fo-recovery-") as tmp:
            path=Path(tmp)/"checkpoint.sqlite"
            deadline=time.monotonic()+15
            def progress(status,remaining,total):
                if time.monotonic()>deadline or total<0 or total*page>MAX_BACKUP_BYTES:
                    raise Stage55SyntheticBookBlocked("Recovery checkpoint budget exceeded")
            with book._conn() as source:
                source.execute("BEGIN")
                original=_state(book,source)
                page=source.execute("PRAGMA page_size").fetchone()[0]
                with closing(sqlite3.connect(path,timeout=5,isolation_level=None)) as dest:
                    source.backup(dest,pages=64,progress=progress,sleep=0.01)
                    dest.execute("PRAGMA journal_mode=DELETE")
                source.commit()
            copied=_read_copy(book,path)
            if copied!=original:
                raise Stage55SyntheticBookBlocked("Recovery checkpoint state mismatch")
            raw=read_bounded_regular_file(path,MAX_BACKUP_BYTES)
            digest=hashlib.sha256(raw).hexdigest()
            output.mkdir(mode=0o700)
            target=output/"checkpoint.sqlite"
            created=False
            try:
                fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
                created=True
                with os.fdopen(fd,"wb") as out:
                    if out.write(raw)!=len(raw):
                        raise OSError("Short checkpoint write")
                    out.flush()
                    os.fsync(out.fileno())
            except (OSError,ValueError):
                if created:
                    target.unlink(missing_ok=True)
                try:
                    output.rmdir()
                except OSError:
                    pass
                raise
            return _report(copied,digest,len(raw),status="PRIVATE_CHECKPOINT_CREATED")
    except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError) as exc:
        if isinstance(exc,Stage55SyntheticBookBlocked):
            raise
        raise Stage55SyntheticBookBlocked("Private recovery checkpoint failed") from exc


def rehearse_checkpoint(book,checkpoint:Path,*,expected_sha256):
    """Verify retained bytes using the existing original-scope verifier.

    A historical checkpoint may be stale relative to the current ledger.
    Never reports that it is safe to replace the current ledger.
    """
    _book(book)
    if (type(expected_sha256) is not str or not SHA.fullmatch(expected_sha256)
            or not isinstance(checkpoint,Path)
            or any(p.is_symlink() for p in (checkpoint,*checkpoint.parents))):
        raise Stage55SyntheticBookBlocked("Explicit nonlinked checkpoint and digest required")
    try:
        raw=read_bounded_regular_file(checkpoint,MAX_BACKUP_BYTES)
        digest=hashlib.sha256(raw).hexdigest()
        if not hmac.compare_digest(digest,expected_sha256):
            raise Stage55SyntheticBookBlocked("Recovery checkpoint digest mismatch")
        with tempfile.TemporaryDirectory(prefix="titan-fo-rehearsal-") as tmp:
            path=Path(tmp)/"checkpoint.sqlite"
            path.write_bytes(raw)
            state=_read_copy(book,path)
        return _report(state,digest,len(raw),status="READ_ONLY_RECOVERY_REHEARSED")
    except (OSError,sqlite3.Error,ValueError,TypeError,OverflowError) as exc:
        if isinstance(exc,Stage55SyntheticBookBlocked):
            raise
        raise Stage55SyntheticBookBlocked("Private recovery rehearsal failed") from exc
