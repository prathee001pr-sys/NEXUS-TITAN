"""Deterministic concurrent read/write and signed writer contention checks."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import runpy
import sqlite3
from threading import Barrier, Event

import pytest

from nexus_titan.operations.isolated_atomic_execution_book import Stage55SyntheticBookBlocked

helper=runpy.run_path(str(Path(__file__).parent/"helpers/fo_synthetic_fixture.py"))
environment,opening,issue,execute,reopen=(helper[k] for k in
    ("environment","opening","issue","execute","reopen"))


@pytest.mark.parametrize("reader_method",["inspect","inspect_local_synthetic_risk_state"])
def test_reader_retains_one_revision_during_concurrent_commit(tmp_path,monkeypatch,reader_method):
    env=environment(tmp_path)
    reader=env["book"]
    writer=dict(env,book=reopen(env))
    op=opening(writer)
    permit=issue(writer,op)
    entered=Event()
    completed=Event()
    original=reader._derive
    def wait_for_writer(conn):
        # The reader has already fetched the journal head. Let the writer
        # commit the next revision before the reader fetches event rows.
        entered.set()
        if not completed.wait(15):
            raise AssertionError("writer did not complete")
        return original(conn)
    def write():
        try:
            assert entered.wait(15)
            return execute(writer,op,permit)
        finally:
            completed.set()
    with monkeypatch.context() as patch:
        patch.setattr(reader,"_derive",wait_for_writer)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending=pool.submit(write)
            result=pool.submit(getattr(reader,reader_method)).result(timeout=25)
            assert pending.result(timeout=25).revision==1
    if reader_method=="inspect":
        assert result.local_integrity_verified
        assert result.revision==0
    else:
        assert result.book_revision==0
    assert reader.snapshot_local_synthetic_portfolio().journal_revision==1


@pytest.mark.parametrize("same_operation",[False,True],ids=("distinct","duplicate"))
def test_concurrent_signed_writers_only_one_capital_reservation(tmp_path,same_operation):
    env=environment(tmp_path)
    other=dict(env,book=reopen(env))
    first=opening(env,"a","NIFTY")
    second=first if same_operation else opening(other,"b","BANKNIFTY")
    permits=(issue(env,first),issue(other,second))
    barrier=Barrier(2)
    def work(e,op,permit):
        barrier.wait(timeout=15)
        try:
            return execute(e,op,permit)
        except Stage55SyntheticBookBlocked:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures=[pool.submit(work,e,o,p) for e,o,p in zip((env,other),(first,second),permits)]
        receipts=[f.result(timeout=25) for f in futures]
    committed=[r for r in receipts if r is not None and not r.replayed]
    assert len(committed)==1
    if same_operation:
        assert len([r for r in receipts if r is not None and r.replayed])==1
    else:
        assert receipts.count(None)==1
    snapshot=reopen(env).snapshot_local_synthetic_portfolio()
    assert snapshot.journal_revision==1 and len(snapshot.orders)==1
    assert snapshot.reserved_cents==snapshot.orders[0].open_hold_cents
    assert snapshot.cash_cents==snapshot.initial_cents
    assert snapshot.available_cents+snapshot.reserved_cents==snapshot.cash_cents


def test_overlimit_risk_revision_cannot_be_displayed_or_used(tmp_path):
    env=environment(tmp_path)
    with closing(sqlite3.connect(env["path"])) as db,db:
        db.execute("UPDATE execution_local_risk SET risk_revision=100001 WHERE singleton=1")
    with pytest.raises(Stage55SyntheticBookBlocked):
        env["book"].inspect_local_synthetic_risk_state()
    with pytest.raises(Stage55SyntheticBookBlocked):
        env["book"].snapshot_local_synthetic_portfolio()
    with pytest.raises(Stage55SyntheticBookBlocked):
        reopen(env)
