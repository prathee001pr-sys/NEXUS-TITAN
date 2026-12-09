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


def _prepared_fixture(root):
    a=inputs()
    a["options"]=a["options"].replace(b",100,200\n",b",500,500\n")
    files=prepare_fo_intake(**a)
    for name,payload in files.items():
        target=root/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(payload)
    return hashlib.sha256(files["preparation-evidence.json"]).hexdigest(),files


def test_pinned_prepared_runner_uses_isolated_copy(tmp_path,monkeypatch):
    from scripts import verify_prepared_fo_replay as runner
    digest,files=_prepared_fixture(tmp_path)
    actual=runner.run_local_intake
    copied=[]
    def checked(root,**kwargs):
        assert root!=tmp_path
        copied.append(root)
        assert all((root/name).read_bytes()==data for name,data in files.items()
                   if name!="preparation-evidence.json")
        return actual(root,**kwargs)
    monkeypatch.setattr(runner,"run_local_intake",checked)
    report=runner.run_prepared_replay(tmp_path,expected_evidence_sha256=digest)
    assert report["status"]=="OFFLINE_RESEARCH_REPLAY_ONLY"
    assert report["verified_input_count"]==8
    assert report["quote_replay"]["status"]=="POSITION_CLOSED"
    assert report["live_trading_authorized"] is False
    assert len(copied)==1 and not copied[0].exists()
    assert all((tmp_path/name).read_bytes()==data for name,data in files.items())


@pytest.mark.parametrize("name",["depth.json","replay.json","future/future.csv",
                                "options/chain_0.csv","preparation-evidence.json"])
def test_pinned_runner_rejects_changed_bytes_before_replay(tmp_path,monkeypatch,name):
    from scripts import verify_prepared_fo_replay as runner
    digest,_=_prepared_fixture(tmp_path)
    target=tmp_path/name
    target.write_bytes(target.read_bytes()+b"\n")
    def forbidden(*args,**kwargs):
        pytest.fail("Invalid bundle must never reach replay")
    monkeypatch.setattr(runner,"run_local_intake",forbidden)
    with pytest.raises(ValueError,match="digest mismatch"):
        runner.run_prepared_replay(tmp_path,expected_evidence_sha256=digest)


def test_pinned_runner_rejects_missing_file_and_wrong_digest(tmp_path):
    from scripts.verify_prepared_fo_replay import run_prepared_replay
    digest,_=_prepared_fixture(tmp_path)
    with pytest.raises(ValueError,match="digest mismatch"):
        run_prepared_replay(tmp_path,expected_evidence_sha256="0"*64)
    (tmp_path/"depth.json").unlink()
    with pytest.raises(OSError):
        run_prepared_replay(tmp_path,expected_evidence_sha256=digest)


def test_pinned_runner_rejects_extra_inventory_even_if_evidence_rehashed(tmp_path):
    from scripts.verify_prepared_fo_replay import run_prepared_replay
    _prepared_fixture(tmp_path)
    target=tmp_path/"preparation-evidence.json"
    evidence=json.loads(target.read_bytes())
    evidence["generated_sha256"]["../outside"]="0"*64
    target.write_text(json.dumps(evidence))
    digest=hashlib.sha256(target.read_bytes()).hexdigest()
    with pytest.raises(ValueError,match="inventory"):
        run_prepared_replay(tmp_path,expected_evidence_sha256=digest)


def test_pinned_runner_rejects_rehashed_promotion_claim(tmp_path):
    from scripts.verify_prepared_fo_replay import run_prepared_replay
    _prepared_fixture(tmp_path)
    target=tmp_path/"preparation-evidence.json"
    evidence=json.loads(target.read_bytes())
    evidence["live_trading_authorized"]=True
    target.write_text(json.dumps(evidence))
    digest=hashlib.sha256(target.read_bytes()).hexdigest()
    with pytest.raises(ValueError,match="scope mismatch"):
        run_prepared_replay(tmp_path,expected_evidence_sha256=digest)


def test_pinned_runner_blocks_linked_file(tmp_path):
    from scripts.verify_prepared_fo_replay import run_prepared_replay
    digest,_=_prepared_fixture(tmp_path)
    path=tmp_path/"depth.json"
    moved=tmp_path/"depth-copy.json"
    path.rename(moved)
    try:
        path.symlink_to(moved)
    except (OSError,NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError,match="Linked path"):
        run_prepared_replay(tmp_path,expected_evidence_sha256=digest)


@pytest.mark.parametrize('field,value', [
    ('brokerage_flat_cap', 0), ('gst_pct', 101), ('brokerage_pct', 101),
    ('sebi_per_crore', 10_000_001), ('version', 'v' * 81),
    ('effective_from', '20261101'), ('effective_to', '20261105'),
    ('stt_options_sell_pct', True), ('stamp_duty_options_pct', float('nan')),
])
def test_invalid_cost_schedule_blocked_before_preparation(field, value):
    a = inputs()
    a['plan']['cost_schedule'][field] = value
    with pytest.raises(VendorSampleBlocked, match='cost schedule'):
        prepare_fo_intake(**a)


@pytest.mark.parametrize('name', ['future/future.csv', 'options/chain_0.csv', 'depth.json', 'replay.json', 'intake.json'])
def test_writer_blocks_mutated_payload_without_creating_directory(tmp_path, name):
    from nexus_titan.data.fo_prepare_intake import write_prepared_bundle
    files = prepare_fo_intake(**inputs())
    files[name] += b'\n'
    root = tmp_path / 'candidate'
    with pytest.raises(VendorSampleBlocked, match='evidence or payload'):
        write_prepared_bundle(root, files)
    assert not root.exists()


@pytest.mark.parametrize('field,value', [
    ('live_trading_authorized', True), ('broker_orders_transmitted', False),
    ('source_class_authenticated', True), ('source_class', 'LIVE'),
    ('license_verified', True), ('generated_sha256', {}),
])
def test_writer_rejects_false_evidence_scope(tmp_path, field, value):
    from nexus_titan.data.fo_prepare_intake import write_prepared_bundle
    files = prepare_fo_intake(**inputs())
    evidence = json.loads(files['preparation-evidence.json'])
    evidence[field] = value
    files['preparation-evidence.json'] = json.dumps(evidence).encode()
    root = tmp_path / 'candidate'
    with pytest.raises(VendorSampleBlocked, match='evidence or payload'):
        write_prepared_bundle(root, files)
    assert not root.exists()


def test_writer_rejects_oversized_rehashed_payload(tmp_path):
    from nexus_titan.data.fo_prepare_intake import write_prepared_bundle
    files = prepare_fo_intake(**inputs())
    files['depth.json'] = b'x' * (128 * 1024 + 1)
    evidence = json.loads(files['preparation-evidence.json'])
    evidence['generated_sha256']['depth.json'] = hashlib.sha256(files['depth.json']).hexdigest()
    files['preparation-evidence.json'] = json.dumps(evidence).encode()
    root = tmp_path / 'candidate'
    with pytest.raises(VendorSampleBlocked):
        write_prepared_bundle(root, files)
    assert not root.exists()


@pytest.mark.parametrize('payload', [b'{"schema":1,"schema":2}', b'{"x":1e999}', b'[' * 2000 + b']' * 2000])
def test_writer_strict_evidence_json(tmp_path, payload):
    from nexus_titan.data.fo_prepare_intake import write_prepared_bundle
    files = prepare_fo_intake(**inputs())
    files['preparation-evidence.json'] = payload
    root = tmp_path / 'candidate'
    with pytest.raises(VendorSampleBlocked):
        write_prepared_bundle(root, files)
    assert not root.exists()
