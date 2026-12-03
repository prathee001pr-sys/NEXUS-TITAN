"""Selected-account fail-closed clock and transaction recovery regressions."""
from pathlib import Path
import runpy
import sqlite3

import pytest

from nexus_titan.operations import isolated_atomic_execution_book as ledger
from nexus_titan.operations.fo_risk_boundary import SyntheticFOOperation

helper=runpy.run_path(str(Path(__file__).parent/"helpers/fo_synthetic_fixture.py"))
environment,opening,issue,execute,reopen=(
    helper[k] for k in ("environment","opening","issue","execute","reopen"))


@pytest.mark.parametrize("bad",[True,False,"1760000000",None,float("nan"),
                               float("inf"),-1,0,10**12+1,[]])
def test_bad_clock_blocks_reservation_without_mutation(tmp_path,bad):
    env=environment(tmp_path)
    op=opening(env)
    permit=issue(env,op)
    before=env["book"].snapshot_local_synthetic_portfolio()
    env["book"]=reopen(env,clock=lambda:bad)
    with pytest.raises(ledger.Stage55SyntheticBookBlocked,match="clock unavailable"):
        execute(env,op,permit)
    assert env["book"].snapshot_local_synthetic_portfolio()==before


def test_wall_clock_failure_blocks_reservation(tmp_path):
    env=environment(tmp_path)
    op=opening(env)
    permit=issue(env,op)
    before=env["book"].snapshot_local_synthetic_portfolio()
    def broken():
        raise RuntimeError("test clock failure")
    env["book"]=reopen(env,clock=broken)
    with pytest.raises(ledger.Stage55SyntheticBookBlocked,match="clock unavailable"):
        execute(env,op,permit)
    assert env["book"].snapshot_local_synthetic_portfolio()==before


def test_numeric_fractional_wall_clock_remains_supported(tmp_path):
    env=environment(tmp_path)
    op=opening(env)
    permit=issue(env,op)
    env["book"]=reopen(env,clock=lambda:env["clock"][0]+0.5)
    result=execute(env,op,permit)
    assert not result.replayed and result.revision==1


def test_bad_clock_blocks_valuation_but_not_protective_cancel(tmp_path):
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    env["book"]=reopen(env,clock=lambda:str(env["clock"][0]))
    with pytest.raises(ledger.Stage55SyntheticBookBlocked,match="clock unavailable"):
        env["book"].synthetic_mark_to_market(())
    with pytest.raises(ledger.Stage55SyntheticBookBlocked,match="clock unavailable"):
        env["book"].synthetic_valued_snapshot(())
    result=execute(env,SyntheticFOOperation("CANCEL","cancel",op.order_id))
    assert result.available_cents==env["book"].starting_cents


def test_journal_limit_applies_before_reopening(tmp_path,monkeypatch):
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    execute(env,SyntheticFOOperation("CANCEL","cancel",op.order_id))
    monkeypatch.setattr(ledger,"_MAX_EVENTS",1)
    with pytest.raises(ledger.Stage55SyntheticBookBlocked,match="journal capacity"):
        reopen(env)


def test_event_insert_fault_rolls_back_signed_transaction(tmp_path,monkeypatch):
    env=environment(tmp_path)
    op=opening(env)
    permit=issue(env,op)
    before=env["book"].snapshot_local_synthetic_portfolio()
    original=ledger.Stage55IsolatedSyntheticExecutionBook._write_event
    def fail_after_insert(self,conn,core,hashed):
        original(self,conn,core,hashed)
        raise sqlite3.OperationalError("injected write fault")
    with monkeypatch.context() as patch:
        patch.setattr(ledger.Stage55IsolatedSyntheticExecutionBook,"_write_event",fail_after_insert)
        with pytest.raises(ledger.Stage55SyntheticBookBlocked):
            execute(env,op,permit)
    env["book"]=reopen(env)
    assert env["book"].snapshot_local_synthetic_portfolio()==before
    result=execute(env,op,permit)
    assert result.revision==1 and not result.replayed
    assert execute(env,op,permit).replayed


@pytest.mark.parametrize("bad",["x"*16385,b"\x01\x02",""])
def test_invalid_stored_proof_blocks_recovery(tmp_path,bad):
    from contextlib import closing
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    with closing(sqlite3.connect(env["path"])) as db,db:
        db.execute("UPDATE execution_fo_permits SET permit_json=?",(bad,))
    assert not env["book"].inspect().local_integrity_verified
    with pytest.raises(ledger.Stage55SyntheticBookBlocked,match="proof size or type"):
        reopen(env)
