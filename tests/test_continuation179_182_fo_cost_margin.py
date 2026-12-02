"""Continuation 179–182: indicative cost and brokerless reconciliation checks."""
from dataclasses import replace
from decimal import Decimal, localcontext

import pytest

from nexus_titan.cost.charges import IndianCostConfig, calculate_indian_trade_costs
from nexus_titan.operations.stage131_cost_margin import estimate_cost_margin
from nexus_titan.operations.stage135_fill_reconciliation import reconcile_paper
from nexus_titan.operations.stage96_accounting_review import FOAccountingReview
from nexus_titan.operations.stage99_expiry_margin_review import Stage99SyntheticCase, review_synthetic_batch
from nexus_titan.operations.stage100_fo_reconciliation_gate import Stage100Blocked, reconcile_fo_with_expiry_scenarios


# 179 — brokerless fill event shape and arithmetic; no broker adapter or credentials.
@pytest.mark.parametrize("events", [
    None, [], "not events", (("a",1,1.0),)*5001,
    ((" ",1,1.0),), ((" a",1,1.0),), (("a"*129,1,1.0),),
    (("a",1,10**1000),), (("a",10**1000,1.0),),
])
def test_179_invalid_fill_collection(events):
    with pytest.raises(ValueError):
        reconcile_paper(order_quantity=10,events=events)


@pytest.mark.parametrize("quantity",[True,0,1_000_001])
def test_179_order_quantity_bounds(quantity):
    with pytest.raises(ValueError):
        reconcile_paper(order_quantity=quantity,events=())


def test_179_weighted_fill_average_context_independent():
    with localcontext() as ctx:
        ctx.prec=3
        result=reconcile_paper(order_quantity=5,events=(("a",3,100.12345678),("b",2,102.12345678)))
    assert result.status=="FILLED" and result.total_filled==5 and result.remaining==0
    assert result.weighted_price==pytest.approx(100.92345678,abs=1e-9)
    assert result.reasons==("SIMULATED_EVENTS_ONLY",)


def test_179_empty_events_are_unfilled():
    result=reconcile_paper(order_quantity=5,events=())
    assert result.status=="UNFILLED" and result.weighted_price is None and result.remaining==5


# 180 — configured indicative transaction tariff, not an official fee schedule.
@pytest.mark.parametrize("field,value", [
    ("brokerage_pct",101),("gst_pct",True),("sebi_per_crore",10_000_001),
    ("exchange_turnover_options_pct",10**1000),("stt_options_sell_pct",float("nan")),
    ("version"," "),("effective_date","2026-02-30"),("effective_date","20260401"),
])
def test_180_invalid_cost_config(field,value):
    cfg=replace(IndianCostConfig(),**{field:value})
    with pytest.raises(ValueError):
        calculate_indian_trade_costs("BUY",100,25,"OPTIONS",cfg)


@pytest.mark.parametrize("price,quantity",[(10**1000,1),(1,10**1000),
    (1e9,10**9),(float("inf"),1),(True,1)])
def test_180_invalid_turnover(price,quantity):
    with pytest.raises(ValueError):
        calculate_indian_trade_costs("SELL",price,quantity,"FUTURES")


def test_180_indicative_fee_components_conserve():
    result=calculate_indian_trade_costs("SELL",100,25,"OPTIONS")
    parts=(result.brokerage,result.stt,result.exchange_charges,
           result.sebi_charges,result.stamp_duty,result.gst)
    assert result.total_charges==round(sum(parts),2)
    assert result.stt>0 and result.stamp_duty==0
    assert result.schedule_version==IndianCostConfig().version


# 181 — bounded fixed-point margin estimates; zero supplied margin is no-go.
def margin(**changes):
    params=dict(premium="120",quantity=50,capital="2000",brokerage="20",
                other_fees="3.10",slippage_per_unit="0.5",margin_requirement="1000")
    params.update(changes)
    return estimate_cost_margin(**params)


@pytest.mark.parametrize("field,value",[
    ("premium",True),("capital",10**1000),("brokerage",float("inf")),
    ("other_fees","-0.1"),("slippage_per_unit","1e-1000"),
    ("margin_requirement","1e13"),("premium"," 120"),("premium","1"*100),
    ("capital",Decimal("sNaN")),("quantity",1_000_001),("quantity",True),
])
def test_181_invalid_margin_input(field,value):
    with pytest.raises(ValueError):
        margin(**{field:value})


def test_181_low_precision_cannot_change_capital_check():
    with localcontext() as ctx:
        ctx.prec=3
        result=margin(capital="1048.10")
    assert result.estimated_total_cost==Decimal("48.10")
    assert result.margin_required==Decimal("1048.10")
    assert result.sufficient_capital is True and not result.live_trading_enabled


def test_181_zero_declared_margin_not_sufficient():
    result=margin(margin_requirement="0")
    assert not result.sufficient_capital and result.research_only


# 182 — account and unrelated expiry previews remain structurally separate.
def account(**changes):
    params=dict(market="INDIAN_FO",currency="INR",account_id="offline",
                journal_revision=3,journal_sha256="a"*64,initial_cents=1000000,
                cash_cents=900000,remaining_cost_basis_cents=100000,
                realized_gross_pnl_cents=0,realized_net_pnl_cents=0,
                total_paid_execution_fees_cents=200,unrealized_net_pnl_cents=None,
                synthetic_equity_cents=None,position_count=1,closed_position_count=0,net_pnl_cents=None)
    params.update(changes)
    return FOAccountingReview(**params)


def batch():
    case=Stage99SyntheticCase(contract_id="NIFTY-2026-11-12-CE-25000",underlying="NIFTY",
        instrument_type="OPTIONS_LONG",expiry_date="2026-11-12",
        settlement_timestamp="2026-11-12T15:31:00+05:30",quote_source="SYNTHETIC_TEST_FIXTURE",
        quantity=75,lot_size=25,settlement_spot=25050.0,entry_price=10.0,position_side="LONG",
        option_type="CE",strike=25000.0)
    return review_synthetic_batch((case,))


@pytest.mark.parametrize("changes",[
    {"realized_gross_pnl_cents":-1},{"realized_gross_pnl_cents":201},
    {"initial_cents":0,"cash_cents":0,"remaining_cost_basis_cents":0,"position_count":0},
    {"position_count":0,"remaining_cost_basis_cents":0,"cash_cents":1000000,
     "unrealized_net_pnl_cents":10,"net_pnl_cents":10,"synthetic_equity_cents":1000010},
])
def test_182_account_arithmetic_does_not_hide_invalid_components(changes):
    with pytest.raises(Stage100Blocked):
        reconcile_fo_with_expiry_scenarios(account(**changes),batch())


@pytest.mark.parametrize("field,value",[
    ("synthetic_gross_pnl",None),("synthetic_net_pnl",None),
    ("synthetic_net_pnl",1e9),("is_exercised",1),("settlement_mode","PHYSICAL_STOCK_OBLIGATION"),
    ("contract_id","NIFTY-2026-11-12-FUT"),("lots",1_000_001),
    ("indicative_margin_blocked",10**1000),
])
def test_182_malformed_option_settlement_denied(field,value):
    result=batch()
    bad=replace(result,cases=(replace(result.cases[0],**{field:value}),))
    with pytest.raises(Stage100Blocked):
        reconcile_fo_with_expiry_scenarios(account(),bad)


def test_182_unchanged_account_not_linked_to_synthetic_expiry():
    result=reconcile_fo_with_expiry_scenarios(account(),batch())
    assert result.account_cash_cents==900000 and result.scenario_count==1
    assert not result.expiry_to_journal_linkage_verified and not result.broker_contract_note_verified
    assert not result.official_margin_verified and not result.live_trading_enabled and not result.executable
