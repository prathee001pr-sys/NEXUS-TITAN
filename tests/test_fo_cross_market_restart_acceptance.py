"""Selected synthetic account cross-market capital and restart acceptance."""
from pathlib import Path
import runpy

import pytest

from nexus_titan.operations.fo_risk_boundary import SyntheticFOOperation
from nexus_titan.operations.isolated_atomic_execution_book import Stage55SyntheticBookBlocked

helper=runpy.run_path(str(Path(__file__).parent/"helpers/fo_synthetic_fixture.py"))
environment,opening,issue,execute,reopen=(
    helper[k] for k in ("environment","opening","issue","execute","reopen"))


@pytest.mark.parametrize("first_market,second_market",[
    ("NIFTY","BANKNIFTY"),("BANKNIFTY","NIFTY"),
])
def test_restart_preserves_cross_market_capital_and_veto(tmp_path,first_market,second_market):
    env=environment(tmp_path)
    first=opening(env,"first",first_market)
    second=opening(env,"second",second_market)
    old_second=issue(env,second)
    permit=issue(env,first)
    execute(env,first,permit)
    after_first=env["book"].snapshot_local_synthetic_portfolio()
    env["book"]=reopen(env)
    assert env["book"].snapshot_local_synthetic_portfolio()==after_first
    # A previously signed request cannot allocate from an obsolete account snapshot.
    with pytest.raises(Stage55SyntheticBookBlocked,match="Stale or mismatched"):
        execute(env,second,old_second)
    assert env["book"].snapshot_local_synthetic_portfolio()==after_first
    # Restart and retry of the original operation is idempotent.
    receipt=execute(env,first,permit)
    assert receipt.replayed
    assert env["book"].snapshot_local_synthetic_portfolio()==after_first
    execute(env,second,issue(env,second))
    both=env["book"].snapshot_local_synthetic_portfolio()
    assert len(both.orders)==2
    assert both.reserved_cents==sum(o.open_hold_cents for o in both.orders)
    assert both.available_cents+both.reserved_cents==both.initial_cents
    env["book"].set_local_synthetic_kill_switch(active=True,operation_id="stop")
    env["book"]=reopen(env)
    assert env["book"].snapshot_local_synthetic_portfolio().kill_switch_active
    env["clock"][0]+=300
    # Risk-reducing cancellation remains available during a stop and stale data.
    for i,op in enumerate((first,second)):
        cancel=SyntheticFOOperation("CANCEL",f"cancel-{i}",op.order_id)
        result=execute(env,cancel)
        assert result.trading_authority is False and result.live_orders_transmitted==0
        env["book"]=reopen(env)
    final=env["book"].snapshot_local_synthetic_portfolio()
    assert final.local_integrity_verified and final.kill_switch_active
    assert final.reserved_cents==0 and final.available_cents==final.initial_cents
