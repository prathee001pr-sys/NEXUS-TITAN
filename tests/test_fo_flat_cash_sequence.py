"""Flat sequential capital carry, using the actual existing research replay."""
import hashlib
import json
from pathlib import Path
import runpy

import pytest

from scripts import verify_fo_cash_sequence as seq

fixture=runpy.run_path(str(Path(__file__).parent/"test_fo_independent_replay_batch.py"))
case,manifest=fixture["case"],fixture["manifest"]


def policy(root,rows,**changes):
    p=dict(schema="titan.fo.flat-cash-sequence.v1",
           batch_manifest_sha256=manifest(root,rows),
           initial_cash_paise=1000000,max_filled_entry_debit_bps=10000,
           closed_drawdown_stop_bps=10000,consecutive_loss_stop=12)
    p.update(changes)
    raw=json.dumps(p).encode()
    (root/"sequence.json").write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def cases(root):
    return [case(root,"a","NIFTY","2026-11-02"),
            case(root,"b","BANKNIFTY","2026-11-03")]


def test_actual_replay_carries_cash_not_reset_balances(tmp_path):
    rows=cases(tmp_path)
    digest=policy(tmp_path,rows)
    originals=[(tmp_path/r["folder"]/"replay.json").read_bytes() for r in rows]
    result=seq.verify_sequence(tmp_path,expected_policy_sha256=digest)
    a,b=result["cases"]
    assert result["status"]=="FLAT_RESEARCH_SEQUENCE_COMPLETE"
    assert a["ending_cash_paise"]<a["starting_cash_paise"]
    assert b["starting_cash_paise"]==a["ending_cash_paise"]
    assert b["derived_research_cash"]["original_starting_cash_paise"]==1000000
    assert b["derived_research_cash"]["derived_plan_sha256"]!=b["derived_research_cash"]["original_plan_sha256"]
    assert result["ending_cash_paise"]==1000000+result["net_closed_pnl_paise"]
    assert result["global_risk_veto_verified"] is result["paper_order_authorized"] is False
    assert [(tmp_path/r["folder"]/"replay.json").read_bytes() for r in rows]==originals


def test_loss_stop_prevents_next_replay(tmp_path):
    digest=policy(tmp_path,cases(tmp_path),consecutive_loss_stop=1)
    result=seq.verify_sequence(tmp_path,expected_policy_sha256=digest)
    assert result["status"]=="STOPPED_RESEARCH_LIMIT"
    assert result["stop_reason"]=="CONSECUTIVE_CLOSED_LOSS_LIMIT"
    assert result["completed_cases"]==result["unprocessed_cases"]==1


def test_drawdown_stop_prevents_next_replay(tmp_path):
    digest=policy(tmp_path,cases(tmp_path),closed_drawdown_stop_bps=1)
    result=seq.verify_sequence(tmp_path,expected_policy_sha256=digest)
    assert result["stop_reason"]=="CLOSED_CASH_DRAWDOWN_LIMIT"
    assert result["completed_cases"]==1


def test_filled_entry_debit_cap_rejects_projection(tmp_path):
    digest=policy(tmp_path,cases(tmp_path),max_filled_entry_debit_bps=1)
    with pytest.raises(ValueError,match="entry debit"):
        seq.verify_sequence(tmp_path,expected_policy_sha256=digest)


def test_no_fill_keeps_cash_unchanged(tmp_path):
    rows=[case(tmp_path,"a","NIFTY","2026-11-02",depth=0)]
    result=seq.verify_sequence(tmp_path,expected_policy_sha256=policy(tmp_path,rows))
    assert result["ending_cash_paise"]==1000000
    assert result["net_closed_pnl_paise"]==0
    assert result["cases"][0]["status"]=="NO_ENTRY_FILL"


@pytest.mark.parametrize("key,value",[
    ("initial_cash_paise",True),("initial_cash_paise",0),
    ("max_filled_entry_debit_bps",10001),("closed_drawdown_stop_bps",0),
    ("consecutive_loss_stop",1.5),
])
def test_invalid_policy_denied_before_replay(tmp_path,monkeypatch,key,value):
    digest=policy(tmp_path,cases(tmp_path),**{key:value})
    monkeypatch.setattr(seq,"run_prepared_replay",lambda *a,**k:pytest.fail("unexpected replay"))
    with pytest.raises(ValueError):
        seq.verify_sequence(tmp_path,expected_policy_sha256=digest)


def test_same_date_cross_market_cases_blocked(tmp_path):
    rows=[case(tmp_path,"a","BANKNIFTY","2026-11-02"),
          case(tmp_path,"b","NIFTY","2026-11-02")]
    with pytest.raises(ValueError,match="distinct session"):
        seq.verify_sequence(tmp_path,expected_policy_sha256=policy(tmp_path,rows))


def test_tampered_later_source_rejects_batch(tmp_path):
    digest=policy(tmp_path,cases(tmp_path))
    p=tmp_path/"b"/"replay.json"
    p.write_bytes(p.read_bytes()+b"\n")
    with pytest.raises(ValueError,match="digest mismatch"):
        seq.verify_sequence(tmp_path,expected_policy_sha256=digest)


def test_unresolved_inventory_blocks_cash_carry(tmp_path):
    from nexus_titan.data.fo_prepare_intake import prepare_fo_intake,write_prepared_bundle
    source=runpy.run_path(str(Path(__file__).parent/"test_fo_prepare_intake.py"))["inputs"]()
    source["options"]=b"".join(
        line.replace(b",100,200\n",b",500,500\n" if b"09:16" in line else b",0,500\n")
        for line in source["options"].splitlines(keepends=True))
    evidence=write_prepared_bundle(tmp_path/"a",prepare_fo_intake(**source))
    rows=[dict(folder="a",evidence_sha256=evidence,session_date="2026-11-02",underlying="NIFTY")]
    digest=policy(tmp_path,rows)
    with pytest.raises(ValueError,match="Unresolved inventory"):
        seq.verify_sequence(tmp_path,expected_policy_sha256=digest)


def test_selected_scorecard_scores_processed_cases_only(tmp_path):
    rows = cases(tmp_path)
    result = seq.verify_sequence(tmp_path, expected_policy_sha256=policy(tmp_path, rows, consecutive_loss_stop=1))
    stats = result["selected_case_statistics"]
    assert stats["cases"] == stats["closed_cases"] == 1
    assert stats["estimated_fees_all_processed_cases_paise"] == result["estimated_fees_paise"]
    assert stats["closed_case_profit_factor"] == "0.0000"
    assert stats["mean_closed_case_net_pnl_paise"] == f"{result['net_closed_pnl_paise']}.0000"
    assert result["by_underlying"]["BANKNIFTY"]["cases"] == 0


def test_no_fill_has_zero_fill_rate_and_undefined_closed_metrics(tmp_path):
    rows = [case(tmp_path, "zero", "NIFTY", "2026-11-02", depth=0)]
    result = seq.verify_sequence(tmp_path, expected_policy_sha256=policy(tmp_path, rows))
    stats = result["by_underlying"]["NIFTY"]
    assert stats["entry_fill_pct"] == "0.0000"
    assert stats["no_entry_fill_cases"] == 1
    assert stats["closed_case_profit_factor"] is stats["mean_closed_case_net_pnl_paise"] is None
    assert result["by_underlying"]["BANKNIFTY"]["entry_fill_pct"] is None


def _forward_reconciliation_fixture(tmp_path, *, replay_class=None, claim_class="FABRICATED_QA", include_pin=False):
    from scripts import inspect_fo_forward_progress as progress
    forward = tmp_path/"forward"
    forward.mkdir()
    replay = tmp_path/"replay"
    replay.mkdir()
    rows = [case(replay,"a","NIFTY","2026-11-02",source_class=replay_class),
            case(replay,"b","NIFTY","2026-11-03",source_class=replay_class)]
    pin = policy(replay, rows)
    result = seq.verify_sequence(replay, expected_policy_sha256=pin)
    def write(path, obj):
        raw = json.dumps(obj,sort_keys=True).encode()
        path.write_bytes(raw)
        return hashlib.sha256(raw).hexdigest()
    plan = {"schema": progress.PLAN, "trial_id": "synthetic", "strategy_sha256": "a"*64,
            "underlying": "NIFTY", "declared_at": "2026-11-01T18:00:00+05:30",
            "starting_cash_paise": 1000000,
            "sessions": [{"session_date": c["session_date"], "opens_ist":"09:15","closes_ist":"15:30"}
                         for c in result["cases"]]}
    plan_pin = write(forward/"forward-plan.json", plan)
    records = []
    for c in result["cases"]:
        day = c["session_date"]
        folder = forward/day
        folder.mkdir()
        source = ("fabricated source "+day).encode()
        (folder/"source.bin").write_bytes(source)
        fees = c["estimated_fees_paise"]
        claim = {"schema":progress.DAY,"plan_sha256":plan_pin,"session_date":day,
                 "underlying":"NIFTY","observed_at":day+"T16:00:00+05:30",
                 "source_class":claim_class,"source_document_sha256":hashlib.sha256(source).hexdigest(),
                 "outcome":"TRADED","no_trade_reason":None,"opening_cash_paise":c["starting_cash_paise"],
                 "closing_cash_paise":c["ending_cash_paise"],"gross_pnl_paise":c["closed_trade_net_pnl_paise"]+fees,
                 "fees_paise":fees,"closed_trades":1,"risk_breaches":0,"unresolved_orders":0,"unvalued_positions":0}
        if include_pin:
            claim["replay_evidence_sha256"] = c["evidence_sha256"]
        records.append({"session_date":day,"record_sha256":write(folder/"claim.json",claim)})
    ip = write(forward/"forward-index.json",{"schema":progress.INDEX,"plan_sha256":plan_pin,"records":records})
    return dict(root=forward,replay_root=replay,plan_sha256=plan_pin,index_sha256=ip,
                policy_sha256=pin,as_of="2026-11-03T18:00:00+05:30")


def test_forward_reconciliation_fresh_replay(tmp_path):
    from scripts.reconcile_fo_forward_replay import run
    args = _forward_reconciliation_fixture(tmp_path)
    report = run(**args)
    assert report["matched_traded_sessions"] == 2
    assert report["source_class"] == "FABRICATED_QA"
    assert report["source_class_authenticated"] is False
    assert report["forward_paper_performance_verified"] is False
    assert report["paper_order_authorized"] is False
    assert report == run(**args)


@pytest.mark.parametrize("source_class", ["FABRICATED_QA", None])
def test_operator_claim_requires_operator_declared_replay(tmp_path, source_class):
    from scripts.reconcile_fo_forward_replay import run

    args = _forward_reconciliation_fixture(tmp_path, replay_class=source_class,
                                          claim_class="OPERATOR_DECLARED_PAPER", include_pin=True)
    with pytest.raises(ValueError, match="source classes disagree"):
        run(**args)


@pytest.mark.parametrize("include_pin", [False, True])
def test_operator_claim_must_pin_each_selected_replay(tmp_path, include_pin):
    from scripts.reconcile_fo_forward_replay import run

    args = _forward_reconciliation_fixture(tmp_path, replay_class="OPERATOR_DECLARED_PAPER",
                                          claim_class="OPERATOR_DECLARED_PAPER", include_pin=include_pin)
    if not include_pin:
        with pytest.raises(ValueError, match="pin the matching replay"):
            run(**args)
        return
    report = run(**args)
    assert report["replay_source_class"] == report["source_class"] == "OPERATOR_DECLARED_PAPER"
    assert report["source_class_authenticated"] is False
    assert report["forward_paper_performance_verified"] is False


@pytest.mark.parametrize("second_market,second_class", [
    ("NIFTY", "FABRICATED_QA"),
    ("BANKNIFTY", "OPERATOR_DECLARED_PAPER"),
])
def test_cash_sequence_rejects_scope_mixing_before_replay(tmp_path, monkeypatch, second_market, second_class):
    rows = [
        case(tmp_path,"a","NIFTY","2026-11-02",source_class="OPERATOR_DECLARED_PAPER"),
        case(tmp_path,"b",second_market,"2026-11-03",source_class=second_class),
    ]
    pin = policy(tmp_path, rows)
    monkeypatch.setattr(seq, "run_prepared_replay", lambda *a, **k: pytest.fail("unexpected replay"))
    with pytest.raises(ValueError, match="Mixed replay|one market"):
        seq.verify_sequence(tmp_path, expected_policy_sha256=pin)


@pytest.mark.parametrize("fault",["fee","trade_count","risk","tamper"])
def test_forward_reconciliation_rejects_inconsistent_claim(tmp_path,fault):
    from scripts.reconcile_fo_forward_replay import run
    args = _forward_reconciliation_fixture(tmp_path)
    root = args["root"]
    p = root/"2026-11-03"/"claim.json"
    row = json.loads(p.read_bytes())
    if fault == "fee":
        row["fees_paise"] += 1
        row["gross_pnl_paise"] += 1
    elif fault == "trade_count":
        row["closed_trades"] = 2
    elif fault == "risk":
        row["risk_breaches"] = 1
    else:
        (args["replay_root"]/"b"/"replay.json").write_bytes(b"changed")
    if fault != "tamper":
        p.write_text(json.dumps(row))
        ip = root/"forward-index.json"
        idx = json.loads(ip.read_bytes())
        idx["records"][1]["record_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
        ip.write_text(json.dumps(idx))
        args["index_sha256"] = hashlib.sha256(ip.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        run(**args)
