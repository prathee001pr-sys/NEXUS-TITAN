"""Consolidated risk, local data preparation and journal hardening regressions."""
from contextlib import closing
from dataclasses import replace
from datetime import datetime
from decimal import localcontext
import hashlib
import runpy
import sqlite3
from pathlib import Path

import pytest

from nexus_titan.risk.authoritative_risk import AuthoritativeRiskEngine
from nexus_titan.risk.portfolio_risk import PortfolioRiskManager, InstrumentSpec, round_to_tick
from nexus_titan.data.fo_prepare_intake import prepare_fo_intake, write_prepared_bundle
from nexus_titan.data.fo_vendor_sample_screen import VendorSampleBlocked
from nexus_titan.operations.fo_risk_boundary import SyntheticFOOperation
from nexus_titan.operations.synthetic_option_positions import SyntheticCloseAuthorization, SyntheticPositionBlocked
from nexus_titan.operations.isolated_atomic_execution_book import Stage55SyntheticBookBlocked

inputs=runpy.run_path(str(Path(__file__).parent/"test_fo_prepare_intake.py"))["inputs"]
helper=runpy.run_path(str(Path(__file__).parent/"helpers/fo_synthetic_fixture.py"))
environment,opening,issue,execute,reopen=(helper[k] for k in
    ("environment","opening","issue","execute","reopen"))


@pytest.mark.parametrize("changes",[
    {"slippage_buffer":-1},{"slippage_buffer":True},{"slippage_buffer":"1"},
    {"slippage_buffer":float("nan")},{"slippage_buffer":float("inf")},
    {"slippage_buffer":10**400},{"symbol":None},{"symbol":""},{"symbol":" BAD "},
    {"side":None},{"side":"HOLD"},{"entry_price":10**400},{"stop_price":"95"},
])
def test_authoritative_facade_malformed_inputs_deny(changes):
    args=dict(capital=100000,entry_price=100,stop_price=95,symbol="NIFTY")
    args.update(changes)
    result=AuthoritativeRiskEngine().size_and_validate(**args)
    assert not result.approved and result.quantity==0


@pytest.mark.parametrize("side,stop",[("BUY",95),("SELL",105)])
def test_nonnegative_slippage_buffer_does_not_increase_size(side,stop):
    e=AuthoritativeRiskEngine()
    args=dict(capital=100000,entry_price=100,stop_price=stop,symbol="NIFTY",side=side)
    before=e.size_and_validate(**args)
    after=e.size_and_validate(**args,slippage_buffer=2)
    assert before.approved and after.quantity<=before.quantity


def test_decimal_context_cannot_change_tick_rounding():
    with localcontext() as ctx:
        ctx.prec=2
        assert round_to_tick(101.025,0.05)==101.05


@pytest.mark.parametrize("changes",[
    {"capital":10**400},{"entry_price":1e308},{"entry_price":0.001,"stop_price":1,"side":"SELL"},
    {"spec":InstrumentSpec("X",tick_size=10**400)},
    {"spec":InstrumentSpec("X",tick_size=1e-300)},
])
def test_extreme_portfolio_inputs_deny_without_exception(changes):
    args=dict(capital=100000,current_exposure=0,current_open_positions=0,
              realized_daily_loss_pct=0,consecutive_losses=0,entry_price=100,
              stop_price=95,side="BUY")
    args.update(changes)
    result=PortfolioRiskManager().evaluate_order(**args)
    assert not result.approved and result.quantity==0


@pytest.mark.parametrize("bad",["x"*16385,"é"*9000,b"\x01",""])
def test_fill_proof_is_bounded_during_replay(tmp_path,bad):
    env=environment(tmp_path)
    op=opening(env)
    execute(env,op,issue(env,op))
    fill=SyntheticFOOperation("FILL","fill",op.order_id,quantity=5,price_cents=550)
    execute(env,fill,issue(env,fill))
    with closing(sqlite3.connect(env["path"])) as db,db:
        db.execute("UPDATE execution_fo_permits SET permit_json=? WHERE seq=2",(bad,))
    assert not env["book"].inspect().local_integrity_verified
    with pytest.raises(Stage55SyntheticBookBlocked,match="proof size or type"):
        reopen(env)


def test_deep_close_proof_denied():
    with pytest.raises(SyntheticPositionBlocked):
        SyntheticCloseAuthorization.decode("["*2000+"0"+"]"*2000)


@pytest.mark.parametrize("bad",[None,"2026-11-02",datetime(2026,11,2)])
def test_preparation_requires_exact_session_date(bad):
    args=inputs()
    args["session_date"]=bad
    with pytest.raises(VendorSampleBlocked,match="session date"):
        prepare_fo_intake(**args)


def test_overlong_reference_denied():
    args=inputs()
    args["plan"]["depth_source_reference"]=" "*1000+"source"
    with pytest.raises(VendorSampleBlocked):
        prepare_fo_intake(**args)


def test_bundle_writer_returns_independent_digest_and_no_overwrite(tmp_path):
    files=prepare_fo_intake(**inputs())
    root=tmp_path/"new"
    digest=write_prepared_bundle(root,files)
    assert digest==hashlib.sha256(files["preparation-evidence.json"]).hexdigest()
    assert all((root/name).read_bytes()==value for name,value in files.items())
    with pytest.raises(VendorSampleBlocked):
        write_prepared_bundle(root,files)
    assert all((root/name).read_bytes()==value for name,value in files.items())


@pytest.mark.parametrize("failed_name",["future.json","intake.json"])
def test_failed_bundle_write_leaves_no_valid_entrypoint(tmp_path,monkeypatch,failed_name):
    files=prepare_fo_intake(**inputs())
    root=tmp_path/"new"
    original=Path.open
    def fail(path,*args,**kwargs):
        if path.name==failed_name and path.parent==root:
            raise OSError("injected write failure")
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,"open",fail)
    with pytest.raises(OSError):
        write_prepared_bundle(root,files)
    assert not (root/"intake.json").exists()
    assert not root.exists()


def test_wrong_bundle_inventory_never_creates_directory(tmp_path):
    files=prepare_fo_intake(**inputs())
    files["../outside"]=b"invalid"
    with pytest.raises(VendorSampleBlocked):
        write_prepared_bundle(tmp_path/"new",files)
    assert not (tmp_path/"new").exists()
