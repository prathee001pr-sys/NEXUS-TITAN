"""Private bundle preparation and actual existing intake integration."""
from datetime import date
import hashlib
import json

import pytest

from nexus_titan.data.fo_vendor_sample_screen import REQUIRED, VendorSampleBlocked
from nexus_titan.data.fo_prepare_intake import prepare_fo_intake

D=date(2026,11,2)
F="2026-11-02T09:15:00+05:30,FUT,NSE,FUTURES,2026-11-05,50,100,102,99,101,10,20"
O="2026-11-02T09:16:00+05:30,OPT,NIFTY,2026-11-05,100,CE,5,5.5,5,10,20,101,50,100,200"


def inputs():
    common=dict(underlying="NIFTY",expiry_date="2026-11-05",lot_size=50,
                tick_size="0.05",effective_from="2026-11-01",effective_to="2026-11-05")
    master={"schema":"titan.fo.sample-contract-master.v1","source_reference":"fabricated",
            "contracts":[dict(common,symbol="FUT",role="futures"),
                         dict(common,symbol="OPT",role="options",strike="100",option_type="CE"),
                         dict(common,symbol="PUT",role="options",strike="100",option_type="PE")]}
    settings=dict(freeze_quantity=1000,strike_step=50,max_lots_per_trade=10)
    plan=dict(future_symbol="FUT",option_symbol="OPT",chain_symbol="CHAIN",entry_at="2026-11-02T09:16:00+05:30",
              exit_at="2026-11-02T09:17:00+05:30",lots=1,starting_cash_paise=1000000,
              references={k:"fabricated" for k in ("provider_reference","licence_reference",
                                                   "calendar_reference","contract_reference")},
              future_settings=settings.copy(),option_settings=settings.copy(),
              contract_source_declared_verified=True,depth_source_declared_verified=True,
              depth_source_reference="fabricated",declared_holidays=[],
              cost_schedule=dict(version="fixture",source_reference="fabricated",
                    effective_from="2026-11-01",effective_to="2026-11-05",
                    brokerage_pct=0.5,brokerage_flat_cap=2,gst_pct=10,sebi_per_crore=0,
                    stt_options_sell_pct=1,exchange_turnover_options_pct=0,stamp_duty_options_pct=0))
    def raw(role,rows):
        return (",".join(REQUIRED[role])+"\n"+"\n".join(rows)+"\n").encode()
    return dict(futures=raw("futures",[F,F.replace("09:15","09:16")]),
                options=raw("options",[O,O.replace("OPT,","PUT,").replace(",CE,",",PE,"),
                    O.replace("09:16","09:17"),O.replace("09:16","09:17").replace("OPT,","PUT,").replace(",CE,",",PE,")]),
                master=json.dumps(master).encode(),plan=plan,
                futures_mapping={f:f for f in REQUIRED["futures"]},
                options_mapping={f:f for f in REQUIRED["options"]},
                session_date=D,underlying="NIFTY")


def test_reproducible_hashes_and_no_promotion():
    a=inputs()
    files=prepare_fo_intake(**a)
    assert files==prepare_fo_intake(**a)
    ev=json.loads(files["preparation-evidence.json"])
    for name,digest in ev["generated_sha256"].items():
        assert hashlib.sha256(files[name]).hexdigest()==digest
    assert ev["real_replay_verified"] is ev["paper_order_authorized"] is False
    d=json.loads(files["depth.json"])
    assert d["observations"][0]["bid_quantity"]==100
    assert d["observations"][0]["ask_quantity"]==200
    assert "bid_quantity" not in files["options/chain_0.csv"].decode().splitlines()[0]
    assert json.loads(files["options.json"])["dataset_class_claim"]=="UNVERIFIED_RESEARCH_SAMPLE"


def test_existing_intake_end_to_end(tmp_path):
    from scripts.run_fo_local_intake import run_local_intake
    for name,payload in prepare_fo_intake(**inputs()).items():
        target=tmp_path/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(payload)
    report=run_local_intake(tmp_path)
    assert report["status"]=="STRUCTURAL_QA_PASSED_ONLY"
    assert report["futures_bars"]==2 and report["option_snapshots"]==2


@pytest.mark.parametrize("key,value",[
    ("contract_source_declared_verified",False),("depth_source_declared_verified",False),
    ("option_symbol","UNKNOWN"),("lots",True),("lots",100),("starting_cash_paise",0),
    ("entry_at","2026-11-02T09:16:01+05:30"),("exit_at","2026-11-02T09:18:00+05:30"),
    ("exit_at","2026-11-02T09:16:00+05:30"),("declared_holidays",["2026-11-02"]),
    ("references",{}),("cost_schedule",{}),("option_settings",{}),("chain_symbol","OPT"),
])
def test_invalid_plan(key,value):
    a=inputs()
    a["plan"][key]=value
    with pytest.raises(VendorSampleBlocked):
        prepare_fo_intake(**a)


def test_missing_futures_minute_blocks():
    a=inputs()
    a["futures"]=a["futures"].replace(b"09:16",b"09:17")
    with pytest.raises(VendorSampleBlocked):
        prepare_fo_intake(**a)


def test_missing_opposite_quote_blocks():
    a=inputs()
    lines=a["options"].splitlines(keepends=True)
    a["options"]=b"".join(x for x in lines if b",PUT," not in x)
    with pytest.raises(VendorSampleBlocked):
        prepare_fo_intake(**a)


def test_chain_alias_and_provenance():
    files=prepare_fo_intake(**inputs())
    ev=json.loads(files["preparation-evidence.json"])
    assert ev["selected_source_symbol"]=="OPT" and ev["companion_source_symbol"]=="PUT"
    assert ev["selected_option_rows"]==4 and ev["excluded_option_rows"]==0
    assert b",CHAIN," in files["options/chain_0.csv"]
    assert len(files["options/chain_0.csv"].splitlines())==3
    assert json.loads(files["depth.json"])["symbol"]=="CHAIN"


def test_wide_spread_rejected_by_existing_intake(tmp_path):
    from scripts.run_fo_local_intake import run_local_intake
    from nexus_titan.data.option_chain_ingest import OptionChainIngestionError
    a=inputs()
    a["options"]=a["options"].replace(b",5,5.5,5,",b",5,6,5,")
    for name,payload in prepare_fo_intake(**a).items():
        target=tmp_path/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(payload)
    with pytest.raises(OptionChainIngestionError,match="spread"):
        run_local_intake(tmp_path)


@pytest.mark.parametrize("market,kind",[
    ("NIFTY","CE"),("NIFTY","PE"),("BANKNIFTY","CE"),("BANKNIFTY","PE"),
])
def test_prepared_source_to_replay_reconciliation(tmp_path,market,kind):
    from scripts.run_fo_local_intake import run_local_intake
    a=inputs()
    a["underlying"]=market
    a["master"]=a["master"].replace(b"NIFTY",market.encode())
    a["options"]=a["options"].replace(b"NIFTY",market.encode()).replace(b",100,200\n",b",500,500\n")
    if kind=="PE":
        a["plan"]["option_symbol"]="PUT"
    files=prepare_fo_intake(**a)
    for name,payload in files.items():
        target=tmp_path/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(payload)
    report=run_local_intake(tmp_path,quote_replay="replay.json")["quote_replay"]
    assert (report["underlying"],report["option_type"])==(market,kind)
    assert report["status"]=="POSITION_CLOSED"
    assert report["entry"]["filled_units"]==report["exit"]["filled_units"]==50
    assert report["remaining_units"]==report["remaining_cost_basis_paise"]==0
    assert report["ending_cash_paise"]-report["starting_cash_paise"]==report["closed_trade_net_pnl_paise"]
    assert report["realized_net_pnl_paise"]==report["exit"]["notional_paise"]-report["entry"]["notional_paise"]-report["estimated_fees_paise"]
    assert report["market_depth_authenticated"] is report["actual_fills_verified"] is False
    assert report["live_trading_authorized"] is report["paper_order_authorized"] is False
    assert report["broker_orders_transmitted"]==0
    assert all((tmp_path/name).read_bytes()==payload for name,payload in files.items())


@pytest.mark.parametrize("entry_depth,exit_depth,status,remaining",[
    (0,500,"NO_ENTRY_FILL",0),(500,0,"OPEN_POSITION",50),
])
def test_prepared_replay_respects_source_depth(tmp_path,entry_depth,exit_depth,status,remaining):
    from scripts.run_fo_local_intake import run_local_intake
    a=inputs()
    a["options"]=b"".join(
        line.replace(b",100,200\n",f",{500 if b'09:16' in line else exit_depth},{entry_depth if b'09:16' in line else 500}\n".encode())
        for line in a["options"].splitlines(keepends=True))
    for name,payload in prepare_fo_intake(**a).items():
        target=tmp_path/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(payload)
    report=run_local_intake(tmp_path,quote_replay="replay.json")["quote_replay"]
    assert report["status"]==status and report["remaining_units"]==remaining
    assert report["ending_cash_paise"]+report["remaining_cost_basis_paise"]==report["starting_cash_paise"]+(report["realized_net_pnl_paise"] or 0)
    assert report["broker_orders_transmitted"]==0
