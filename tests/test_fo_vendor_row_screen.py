"""Fabricated row samples, no network or trading."""
from datetime import date, datetime
import hashlib
import io

import pytest

from nexus_titan.data.fo_vendor_sample_screen import REQUIRED, VendorSampleBlocked
from nexus_titan.data.fo_vendor_row_screen import inspect_vendor_rows, MAX_BYTES

DAY = date(2026, 11, 2)
F = "2026-11-02T09:15:00+05:30,FUT,NSE,FUTURES,2026-11-05,50,100,102,99,101,10,20"
O = "2026-11-02T09:16:00+05:30,OPT,NIFTY,2026-11-05,100,CE,5,6,5,10,20,101,50,100,200"


def sample(role, *rows):
    return (",".join(REQUIRED[role])+"\n"+"\n".join(rows)+"\n").encode()


def run(role, raw, **kwargs):
    return inspect_vendor_rows(io.BytesIO(raw), role=role,
        mapping={f:f for f in REQUIRED[role]}, session_date=DAY, **kwargs)


def test_futures_gaps_hash_and_no_promotion():
    raw = sample("futures", F, F.replace("09:15", "09:17"))
    r = run("futures", raw, byte_budget=len(raw), row_budget=2)
    assert r["rows_validated"] == 2 and r["within_window_missing_minutes"] == 1
    assert r["sha256"] == hashlib.sha256(raw).hexdigest()
    assert r["bytes"] == len(raw)
    for k in ("actual_market_data_verified","complete_market_coverage_verified",
              "real_replay_verified","paper_order_authorized","live_trading_authorized"):
        assert r[k] is False


def test_options_two_contracts_and_zero_depth():
    second = O.replace("OPT,", "OTHER,").replace(",CE,", ",PE,").replace(",100,200", ",0,200")
    r = run("options", sample("options", O, second))
    assert r["contract_count"] == 2 and r["zero_side_depth_rows"] == 1
    assert r["execution_depth_verified"] is False


@pytest.mark.parametrize("row", [
    F.replace("+05:30","Z"), F.replace("09:15","09:14"),
    F.replace("09:15","15:30"), F.replace("09:15:00","09:15:01"),
    F.replace("2026-11-05","2026-11-01"), F.replace(",50,",",0,"),
    F.replace(",102,99,",",98,99,"), F.replace(",100,102,",",NaN,102,"),
    F.replace(",10,20",",-1,20"), F.replace(",NSE,",",BSE,"),
    F.replace("2026-11-02T","2026-11-03T"),
    F+",extra", F.replace(",FUT,",",,"),
])
def test_invalid_futures_rows(row):
    with pytest.raises(VendorSampleBlocked):
        run("futures", sample("futures",row))


@pytest.mark.parametrize("row", [
    O.replace(",5,6,5,",",7,6,5,"), O.replace(",5,6,5,",",0,6,5,"),
    O.replace(",CE,",",XX,"), O.replace(",NIFTY,",",OTHER,"),
    O.replace(",100,200",",100,-1"), O.replace(",100,200",",100,2.5"),
    O.replace(",10,20,",",10,,"),
])
def test_invalid_option_rows(row):
    with pytest.raises(VendorSampleBlocked):
        run("options", sample("options",row))


@pytest.mark.parametrize("role,rows", [
    ("futures",(F,F)),
    ("futures",(F.replace("09:15","09:17"),F)),
    ("futures",(F,F.replace("09:15","09:16").replace(",FUT,",",OTHER,"))),
    ("options",(O,O)),
    ("options",(O,O.replace("09:16","09:17").replace(",50,100,200",",25,100,200"))),
    ("options",(O,O.replace("OPT,","OTHER,"))),
])
def test_duplicate_order_and_identity_checks(role,rows):
    with pytest.raises(VendorSampleBlocked):
        run(role, sample(role,*rows))


@pytest.mark.parametrize("kwargs",[
    {"byte_budget":True},{"byte_budget":MAX_BYTES+1},{"byte_budget":10},
    {"row_budget":0},{"row_budget":True},{"row_budget":1},
])
def test_budgets(kwargs):
    with pytest.raises(VendorSampleBlocked):
        run("futures", sample("futures",F,F.replace("09:15","09:16")),**kwargs)


def test_empty_and_oversized_rows():
    for raw in [(",".join(REQUIRED["futures"])+"\n").encode(),
                sample("futures", "x"*16385)]:
        with pytest.raises(VendorSampleBlocked):
            run("futures",raw)
