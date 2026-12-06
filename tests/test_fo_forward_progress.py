"""Forward session tracking from synthetic claims, not authenticated trading."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts import inspect_fo_forward_progress as runner
from scripts.build_fo_runner import build


def write(path, value):
    raw = json.dumps(value, sort_keys=True).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def setup(root, market="NIFTY"):
    plan = {"schema": runner.PLAN, "trial_id": "test-trial", "strategy_sha256": "a"*64,
            "underlying": market, "declared_at": "2026-12-03T18:00:00+05:30",
            "starting_cash_paise": 10000, "sessions": [
                {"session_date": "2026-12-"+day, "opens_ist": "09:15", "closes_ist": "15:30"}
                for day in ("04", "07", "08")]}
    pin = write(root / "forward-plan.json", plan)
    return plan, pin


def claim(root, plan, pin, day, *, opening=10000, net=-100, no_trade=False, unsafe=False):
    folder = root / day
    folder.mkdir()
    source = ("fabricated QA evidence " + day).encode()
    (folder / "source.bin").write_bytes(source)
    row = {"schema": runner.DAY, "plan_sha256": pin, "session_date": day,
           "underlying": plan["underlying"], "observed_at": day+"T16:00:00+05:30",
           "source_class": "FABRICATED_QA", "source_document_sha256": hashlib.sha256(source).hexdigest(),
           "outcome": "NO_TRADE" if no_trade else "TRADED",
           "no_trade_reason": "NO_SIGNAL" if no_trade else None,
           "opening_cash_paise": opening, "closing_cash_paise": opening + (0 if no_trade else net),
           "gross_pnl_paise": 0 if no_trade else net+10, "fees_paise": 0 if no_trade else 10,
           "closed_trades": 0 if no_trade else 1, "risk_breaches": int(unsafe),
           "unresolved_orders": 0, "unvalued_positions": 0}
    return {"session_date": day, "record_sha256": write(folder / "claim.json", row)}


def index(root, pin, rows):
    return write(root / "forward-index.json", {"schema": runner.INDEX, "plan_sha256": pin, "records": rows})


def inspect(root, pin, rows, now="2026-12-08T18:00:00+05:30"):
    return runner.inspect_progress(root, plan_sha256=pin, index_sha256=index(root,pin,rows), as_of=now)


@pytest.mark.parametrize("market", ["NIFTY","BANKNIFTY"])
def test_complete_claimed_sessions_with_no_trade(tmp_path, market):
    plan, pin = setup(tmp_path, market)
    rows = [claim(tmp_path, plan, pin, "2026-12-04"),
            claim(tmp_path, plan, pin, "2026-12-07", opening=9900, no_trade=True),
            claim(tmp_path, plan, pin, "2026-12-08", opening=9900, net=200)]
    r = inspect(tmp_path, pin, rows)
    assert r["status"] == "ALL_DECLARED_SESSIONS_RECORDED_UNVERIFIED"
    assert r["contiguous_flat_clean_sessions"] == 3
    assert r["contiguous_claimed_net_pnl_paise"] == 100
    assert r["contiguous_claimed_ending_cash_paise"] == 10100
    assert r["contiguous_claimed_max_day_close_drawdown_bps"] == 100
    assert r["underlying"] == market
    assert not r["forward_paper_performance_verified"] and not r["live_trading_authorized"]
    assert r["broker_orders_transmitted"] == 0


def test_empty_index_future_and_due(tmp_path):
    _, pin = setup(tmp_path)
    r = inspect(tmp_path,pin,[], "2026-12-04T10:00:00+05:30")
    assert r["status"] == "IN_PROGRESS_UNVERIFIED" and r["due_sessions"] == 0
    r = inspect(tmp_path,pin,[], "2026-12-04T15:30:00+05:30")
    assert r["missing_due_dates"] == ["2026-12-04"] and r["status"] == "REVIEW_REQUIRED"
    assert r["contiguous_claimed_net_pnl_paise"] is None


def test_missing_middle_day_excludes_later_cash(tmp_path):
    plan,pin = setup(tmp_path)
    rows = [claim(tmp_path,plan,pin,"2026-12-04"),
            claim(tmp_path,plan,pin,"2026-12-08",opening=5000)]
    r = inspect(tmp_path,pin,rows)
    assert r["missing_due_dates"] == ["2026-12-07"]
    assert r["contiguous_flat_clean_sessions"] == 1
    assert r["contiguous_claimed_net_pnl_paise"] == -100
    assert r["sessions"][-1]["cash_continuity_checked"] is None


def test_unsafe_day_ends_clean_prefix(tmp_path):
    plan,pin = setup(tmp_path)
    rows = [claim(tmp_path,plan,pin,"2026-12-04",unsafe=True)]
    r = inspect(tmp_path,pin,rows,"2026-12-04T18:00:00+05:30")
    assert r["status"] == "REVIEW_REQUIRED" and r["review_required_sessions"] == 1
    assert r["contiguous_claimed_net_pnl_paise"] is None


@pytest.mark.parametrize("field,value", [
    ("closing_cash_paise", 9999), ("closed_trades", True), ("underlying", "BANKNIFTY"),
    ("observed_at", "2026-12-04T15:29:59+05:30"), ("observed_at", "2026-12-05T16:00:00+05:30"),
    ("source_document_sha256", "0"*64), ("no_trade_reason", "NO_SIGNAL"),
    ("source_class", "AUTHENTICATED_BROKER")])
def test_invalid_claim_blocks(tmp_path,field,value):
    plan,pin = setup(tmp_path)
    row = claim(tmp_path,plan,pin,"2026-12-04")
    path = tmp_path/"2026-12-04/claim.json"
    data = json.loads(path.read_bytes())
    data[field] = value
    row["record_sha256"] = write(path,data)
    with pytest.raises(ValueError):
        inspect(tmp_path,pin,[row])


def test_future_claim_blocks(tmp_path):
    plan,pin = setup(tmp_path)
    row = claim(tmp_path,plan,pin,"2026-12-04")
    with pytest.raises(ValueError):
        inspect(tmp_path,pin,[row],"2026-12-04T15:45:00+05:30")


def test_contiguous_cash_drift_blocks(tmp_path):
    plan,pin = setup(tmp_path)
    rows = [claim(tmp_path,plan,pin,"2026-12-04"),
            claim(tmp_path,plan,pin,"2026-12-07",opening=10000)]
    with pytest.raises(ValueError,match="opening cash"):
        inspect(tmp_path,pin,rows)


@pytest.mark.parametrize("mutation", ["duplicate", "unordered", "plan-pin", "document"])
def test_index_and_document_integrity(tmp_path,mutation):
    plan,pin = setup(tmp_path)
    a = claim(tmp_path,plan,pin,"2026-12-04")
    b = claim(tmp_path,plan,pin,"2026-12-07",opening=9900)
    rows = [a,b]
    if mutation == "duplicate":
        rows = [a,a]
    elif mutation == "unordered":
        rows.reverse()
    elif mutation == "document":
        (tmp_path/"2026-12-04/source.bin").write_bytes(b"changed")
    ip = index(tmp_path,pin,rows)
    if mutation == "plan-pin":
        pin = "0"*64
    with pytest.raises(ValueError):
        runner.inspect_progress(tmp_path,plan_sha256=pin,index_sha256=ip,
                                as_of="2026-12-08T18:00:00+05:30")


def test_portable_progress_and_blocked(tmp_path):
    plan,pin = setup(tmp_path)
    ip = index(tmp_path,pin,[])
    app = tmp_path/"runner.pyz"
    build(app)
    cmd = [sys.executable,"-I","-S",str(app),"forward-progress","--root",str(tmp_path),
           "--plan-sha256",pin,"--index-sha256",ip,"--as-of","2026-12-04T18:00:00+05:30"]
    result = subprocess.run(cmd,cwd=tmp_path,capture_output=True,text=True,timeout=30)
    assert result.returncode == 3
    assert json.loads(result.stdout)["missing_due_dates"] == ["2026-12-04"]
    (tmp_path/"forward-index.json").write_bytes(b"tampered")
    result = subprocess.run(cmd,cwd=tmp_path,capture_output=True,text=True,timeout=30)
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "BLOCKED"
    assert str(tmp_path) not in result.stdout


def test_no_data_requires_review(tmp_path):
    plan,pin = setup(tmp_path)
    row = claim(tmp_path,plan,pin,"2026-12-04",no_trade=True)
    path = tmp_path/"2026-12-04/claim.json"
    data = json.loads(path.read_bytes())
    data["no_trade_reason"] = "DATA_UNAVAILABLE"
    row["record_sha256"] = write(path,data)
    r = inspect(tmp_path,pin,[row],"2026-12-04T18:00:00+05:30")
    assert r["status"] == "REVIEW_REQUIRED"
    assert r["contiguous_flat_clean_sessions"] == 0
    assert r["contiguous_claimed_net_pnl_paise"] is None


def _extension_fixture(root):
    plan, pin = setup(root)
    a = claim(root, plan, pin, "2026-12-04")
    prior = index(root, pin, [a])
    (root / "forward-previous-index.json").write_bytes((root / "forward-index.json").read_bytes())
    b = claim(root, plan, pin, "2026-12-07", opening=9900)
    current = index(root, pin, [a, b])
    return plan, pin, a, b, prior, current


def test_forward_extension_replays_previous_and_current_claims(tmp_path):
    _, pin, a, b, prior, current = _extension_fixture(tmp_path)
    kwargs = dict(plan_sha256=pin, index_sha256=current, as_of="2026-12-07T18:00:00+05:30",
                  previous_index_sha256=prior, previous_as_of="2026-12-04T18:00:00+05:30")
    report = runner.inspect_extension(tmp_path, **kwargs)
    assert report == runner.inspect_extension(tmp_path, **kwargs)
    assert report["contiguous_flat_clean_sessions"] == 2
    ext = report["index_extension"]
    assert ext["previous_records_unchanged"] is True
    assert ext["previous_recorded_sessions"] == ext["appended_sessions"] == 1
    assert ext["appended_dates"] == ["2026-12-07"]
    assert ext["independent_chronology_verified"] is False
    assert ext["forward_paper_performance_verified"] is False
    assert ext["live_trading_authorized"] is False
    assert ext["broker_orders_transmitted"] == 0


@pytest.mark.parametrize("fault", ["removed", "changed-claim", "wrong-pin", "time-reversal", "old-observation"])
def test_forward_extension_blocks_invalid_history(tmp_path, fault):
    _, pin, a, b, prior, current = _extension_fixture(tmp_path)
    earlier = "2026-12-04T18:00:00+05:30"
    later = "2026-12-07T18:00:00+05:30"
    if fault == "removed":
        current = index(tmp_path, pin, [b])
    elif fault == "changed-claim":
        path = tmp_path / "2026-12-04/claim.json"
        row = json.loads(path.read_bytes())
        row["source_class"] = "OPERATOR_DECLARED_PAPER"
        a["record_sha256"] = write(path, row)
        current = index(tmp_path, pin, [a, b])
    elif fault == "wrong-pin":
        prior = "0"*64
    elif fault == "time-reversal":
        earlier = later
    else:
        earlier = "2026-12-07T17:00:00+05:30"
    with pytest.raises(ValueError):
        runner.inspect_extension(tmp_path, plan_sha256=pin, index_sha256=current, as_of=later,
                                 previous_index_sha256=prior, previous_as_of=earlier)


def test_forward_extension_portable_cli_and_missing_pair(tmp_path):
    _, pin, _, _, prior, current = _extension_fixture(tmp_path)
    app = tmp_path / "runner.pyz"
    build(app)
    cmd = [sys.executable, "-I", "-S", str(app), "forward-progress", "--root", str(tmp_path),
           "--plan-sha256", pin, "--index-sha256", current, "--as-of", "2026-12-07T18:00:00+05:30",
           "--previous-index-sha256", prior]
    blocked = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert blocked.returncode == 2 and json.loads(blocked.stdout)["status"] == "BLOCKED"
    result = subprocess.run(cmd + ["--previous-as-of", "2026-12-04T18:00:00+05:30"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["index_extension"]["appended_sessions"] == 1


def _source_class(root, record, label):
    path = root/record["session_date"]/"claim.json"
    body = json.loads(path.read_bytes())
    body["source_class"] = label
    record["record_sha256"] = write(path,body)


@pytest.mark.parametrize("first_operator", [False, True])
def test_mixed_qa_and_operator_sources_block_cash_aggregation(tmp_path,first_operator):
    plan,pin = setup(tmp_path)
    a = claim(tmp_path,plan,pin,"2026-12-04")
    b = claim(tmp_path,plan,pin,"2026-12-07",opening=9900)
    _source_class(tmp_path,a if first_operator else b,"OPERATOR_DECLARED_PAPER")
    with pytest.raises(ValueError,match="Mixed source"):
        inspect(tmp_path,pin,[a,b],"2026-12-07T18:00:00+05:30")


def test_operator_only_is_labelled_but_not_authenticated(tmp_path):
    plan,pin = setup(tmp_path)
    a = claim(tmp_path,plan,pin,"2026-12-04")
    _source_class(tmp_path,a,"OPERATOR_DECLARED_PAPER")
    r = inspect(tmp_path,pin,[a],"2026-12-04T18:00:00+05:30")
    assert r["source_class"] == "OPERATOR_DECLARED_PAPER"
    assert r["source_class_authenticated"] is False
    assert r["forward_paper_performance_verified"] is False
    assert r["contiguous_claimed_net_pnl_paise"] == -100


def test_append_only_extension_cannot_switch_source_class(tmp_path):
    _,pin,a,b,prior,_ = _extension_fixture(tmp_path)
    _source_class(tmp_path,b,"OPERATOR_DECLARED_PAPER")
    current = index(tmp_path,pin,[a,b])
    with pytest.raises(ValueError,match="Mixed source"):
        runner.inspect_extension(tmp_path,plan_sha256=pin,index_sha256=current,
            as_of="2026-12-07T18:00:00+05:30",previous_index_sha256=prior,
            previous_as_of="2026-12-04T18:00:00+05:30")


def test_empty_forward_inventory_does_not_claim_source_class(tmp_path):
    _,pin = setup(tmp_path)
    report = inspect(tmp_path,pin,[],"2026-12-04T10:00:00+05:30")
    assert report["source_class"] is None
    assert report["source_class_authenticated"] is False
