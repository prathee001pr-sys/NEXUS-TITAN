"""Real local replay integration; all fixture source data is fabricated."""
from datetime import date
import hashlib
import json
from pathlib import Path
import runpy

import pytest

from nexus_titan.data.fo_prepare_intake import prepare_fo_intake, write_prepared_bundle
from scripts import verify_fo_replay_batch as runner

inputs=runpy.run_path(str(Path(__file__).parent/"test_fo_prepare_intake.py"))["inputs"]


def case(root,name,market,day,*,depth=500,source_class=None):
    a=inputs()
    a["underlying"]=market
    a["session_date"]=date.fromisoformat(day)
    for k in ("futures","options","master"):
        a[k]=a[k].replace(b"NIFTY",market.encode()).replace(b"2026-11-02",day.encode())
    for k in ("entry_at","exit_at"):
        a["plan"][k]=a["plan"][k].replace("2026-11-02",day)
    a["options"]=a["options"].replace(b",100,200\n",f",{depth},{depth}\n".encode())
    if source_class is not None:
        a["plan"]["source_class"] = source_class
    ev=write_prepared_bundle(root/name,prepare_fo_intake(**a))
    return dict(folder=name,evidence_sha256=ev,session_date=day,underlying=market)


def manifest(root,cases):
    raw=json.dumps({"schema":"titan.fo.independent-replay-batch.v1","cases":cases}).encode()
    (root/"batch.json").write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_multiple_cases_separate_market_capital_and_no_fill(tmp_path):
    rows=[case(tmp_path,"a","NIFTY","2026-11-02"),
          case(tmp_path,"b","BANKNIFTY","2026-11-03",depth=0)]
    digest=manifest(tmp_path,rows)
    report=runner.verify_batch(tmp_path,expected_manifest_sha256=digest)
    assert report["verified_cases"]==2
    assert report["cases"][0]["status"]=="POSITION_CLOSED"
    assert report["cases"][1]["status"]=="NO_ENTRY_FILL"
    assert report["by_underlying"]["NIFTY"]["closed_cases"]==1
    assert report["by_underlying"]["BANKNIFTY"]["no_entry_fill_cases"]==1
    assert report["by_underlying"]["BANKNIFTY"]["independent_closed_case_net_pnl_sum_paise"] is None
    assert report["capital_carried_between_cases"] is False
    assert report["by_underlying"]["NIFTY"]["combined_capital_or_equity_paise"] is None
    assert report["broker_orders_transmitted"]==0


@pytest.mark.parametrize("mutation",["duplicate","unordered","identity","digest","path"])
def test_bad_plan_blocked_before_first_replay(tmp_path,monkeypatch,mutation):
    a=case(tmp_path,"a","NIFTY","2026-11-02")
    b=case(tmp_path,"b","BANKNIFTY","2026-11-03")
    rows=[a,b]
    if mutation=="duplicate":
        rows=[a,a]
    elif mutation=="unordered":
        rows=[b,a]
    elif mutation=="identity":
        b["underlying"]="NIFTY"
    elif mutation=="digest":
        b["evidence_sha256"]="0"*64
    else:
        b["folder"]="../b"
    digest=manifest(tmp_path,rows)
    monkeypatch.setattr(runner,"run_prepared_replay",lambda *a,**k:pytest.fail("unexpected replay"))
    with pytest.raises(ValueError):
        runner.verify_batch(tmp_path,expected_manifest_sha256=digest)


def test_tampered_second_bundle_blocks_complete_batch(tmp_path):
    rows=[case(tmp_path,"a","NIFTY","2026-11-02"),
          case(tmp_path,"b","BANKNIFTY","2026-11-03")]
    digest=manifest(tmp_path,rows)
    path=tmp_path/"b"/"depth.json"
    path.write_bytes(path.read_bytes()+b"\n")
    with pytest.raises(ValueError,match="digest mismatch"):
        runner.verify_batch(tmp_path,expected_manifest_sha256=digest)


def test_wrong_manifest_digest_blocks_before_replay(tmp_path):
    manifest(tmp_path,[case(tmp_path,"a","NIFTY","2026-11-02")])
    with pytest.raises(ValueError,match="manifest digest"):
        runner.verify_batch(tmp_path,expected_manifest_sha256="0"*64)


def test_false_authority_and_bad_economics_block(tmp_path,monkeypatch):
    a=case(tmp_path,"a","NIFTY","2026-11-02")
    digest=manifest(tmp_path,[a])
    original=runner.run_prepared_replay
    result=original(tmp_path/"a",expected_evidence_sha256=a["evidence_sha256"])
    monkeypatch.setattr(runner,"run_prepared_replay",lambda *a,**k:result)
    result["quote_replay"]["ending_cash_paise"]+=1
    with pytest.raises(ValueError,match="conservation"):
        runner.verify_batch(tmp_path,expected_manifest_sha256=digest)
    result["quote_replay"]["ending_cash_paise"]-=1
    result["live_trading_authorized"]=True
    with pytest.raises(ValueError,match="scope"):
        runner.verify_batch(tmp_path,expected_manifest_sha256=digest)


def test_no_case_path_or_market_data_in_cli_failure(tmp_path,capsys):
    manifest(tmp_path,[case(tmp_path,"a","NIFTY","2026-11-02")])
    assert runner.main(["--root",str(tmp_path),"--manifest-sha256","0"*64])==2
    raw=capsys.readouterr().out
    assert str(tmp_path) not in raw
    assert json.loads(raw)["verified_cases"]==0


@pytest.mark.parametrize("field",["entry-cash","entry-inventory","exit-cash",
                                   "exit-inventory","fee-total","entry-notional"])
def test_leg_accounting_mismatch_denied(tmp_path,monkeypatch,field):
    a=case(tmp_path,"a","NIFTY","2026-11-02")
    digest=manifest(tmp_path,[a])
    result=runner.run_prepared_replay(tmp_path/"a",expected_evidence_sha256=a["evidence_sha256"])
    q=result["quote_replay"]
    row,key={
        "entry-cash":(q["entry"],"cash_after_paise"),
        "entry-inventory":(q["entry"],"inventory_after_units"),
        "exit-cash":(q["exit"],"cash_after_paise"),
        "exit-inventory":(q["exit"],"inventory_after_units"),
        "fee-total":(q,"estimated_fees_paise"),
        "entry-notional":(q["entry"],"notional_paise"),
    }[field]
    row[key]+=1
    monkeypatch.setattr(runner,"run_prepared_replay",lambda *a,**k:result)
    with pytest.raises(ValueError,match="leg conservation"):
        runner.verify_batch(tmp_path,expected_manifest_sha256=digest)


def test_selected_case_ratios_use_closed_net_results_and_requested_units():
    def row(status, pnl, filled):
        return dict(status=status, closed_trade_net_pnl_paise=pnl, estimated_fees_paise=10 if filled else 0,
                    entry_requested_units=50, entry_filled_units=filled)

    cases = [row("POSITION_CLOSED", 101, 25), row("POSITION_CLOSED", -30, 50),
             row("POSITION_CLOSED", 0, 50), row("OPEN_POSITION", None, 25),
             row("NO_ENTRY_FILL", None, 0)]
    stats = runner.selected_case_statistics(cases)
    assert stats["closed_case_profit_factor"] == "3.3667"
    assert stats["mean_closed_case_net_pnl_paise"] == "23.6667"
    assert stats["entry_fill_pct"] == "60.0000"
    assert stats["estimated_fees_all_processed_cases_paise"] == 40
    assert stats["winning_closed_net_pnl_paise"] - stats["losing_closed_net_pnl_abs_paise"] == 71
    assert stats["breakeven_closed_cases"] == 1
    assert runner.selected_case_statistics(cases[:1])["closed_case_profit_factor"] is None


@pytest.mark.parametrize("field", ["entry-unfilled", "exit-unfilled", "snapshot", "future-depth",
                                  "future-bar", "exit-order", "same-snapshot", "boolean-unfilled", "fill-status"])
def test_leg_identity_mismatch_denied(tmp_path, monkeypatch, field):
    a = case(tmp_path, "a", "NIFTY", "2026-11-02")
    digest = manifest(tmp_path, [a])
    result = runner.run_prepared_replay(tmp_path/"a", expected_evidence_sha256=a["evidence_sha256"])
    q = result["quote_replay"]
    entry, exit_leg = q["entry"], q["exit"]
    if field == "entry-unfilled":
        entry["unfilled_units"] += q["lot_size"]
    elif field == "exit-unfilled":
        exit_leg["unfilled_units"] += q["lot_size"]
    elif field == "snapshot":
        entry["snapshot_sha256"] = "invalid"
    elif field == "future-depth":
        entry["depth_as_of"] = exit_leg["observed_at"]
    elif field == "future-bar":
        entry["futures_closed_at"] = exit_leg["observed_at"]
    elif field == "exit-order":
        exit_leg["observed_at"] = entry["observed_at"]
    elif field == "same-snapshot":
        exit_leg["snapshot_sha256"] = entry["snapshot_sha256"]
    elif field == "fill-status":
        entry["status"] = "UNFILLED"
    else:
        entry["unfilled_units"] = False
    monkeypatch.setattr(runner, "run_prepared_replay", lambda *a, **k: result)
    with pytest.raises(ValueError):
        runner.verify_batch(tmp_path, expected_manifest_sha256=digest)
