"""Causal pair and operator-declared metadata tests; fabricated fixtures."""
from datetime import date
import json

import pytest

from nexus_titan.data.fo_vendor_sample_screen import REQUIRED, VendorSampleBlocked
from nexus_titan.data.fo_session_pair_audit import audit_fo_session_pair

D = date(2026,11,2)
F = "2026-11-02T09:15:00+05:30,FUT,NSE,FUTURES,2026-11-05,50,100,102,99,101,10,20"
O = "2026-11-02T09:16:00+05:30,OPT,NIFTY,2026-11-05,100,CE,5,6,5,10,20,101,50,100,200"


def master():
    common = dict(underlying="NIFTY", expiry_date="2026-11-05", lot_size=50,
                  tick_size="0.05", effective_from="2026-11-01", effective_to="2026-11-05")
    return {"schema":"titan.fo.sample-contract-master.v1","source_reference":"fabricated",
            "contracts":[dict(common, symbol="FUT",role="futures"),
                         dict(common, symbol="OPT",role="options",strike="100",option_type="CE")]}


def raw(role, rows):
    return (",".join(REQUIRED[role])+"\n"+"\n".join(rows)+"\n").encode()


def run(f=(F,), o=(O,), m=None, **kwargs):
    return audit_fo_session_pair(raw("futures",f),raw("options",o),
        json.dumps(master() if m is None else m).encode(),
        futures_mapping={x:x for x in REQUIRED["futures"]},
        options_mapping={x:x for x in REQUIRED["options"]},
        session_date=D, underlying="NIFTY", **kwargs)


def test_exact_completion_and_no_promotion():
    result = run()
    assert result["aligned_option_rows"] == 1
    assert result["max_completed_bar_age_microseconds"] == 0
    assert result["declared_metadata_consistent"] is True
    for k in ("official_contract_metadata_verified","actual_market_data_verified",
              "real_replay_verified","paper_order_authorized","live_trading_authorized"):
        assert result[k] is False


def test_uses_latest_completed_not_current_bar():
    result = run(f=(F,F.replace("09:15","09:16")),
                 o=(O.replace("09:16:00","09:16:30"),))
    assert result["max_completed_bar_age_microseconds"] == 30_000_000


@pytest.mark.parametrize("stamp",["09:15:00","09:15:59.999999","09:17:00.000001"])
def test_future_leakage_and_staleness(stamp):
    with pytest.raises(VendorSampleBlocked):
        run(o=(O.replace("09:16:00",stamp),))


def test_age_boundary():
    assert run(o=(O.replace("09:16:00","09:17:00"),))["max_completed_bar_age_microseconds"] == 60_000_000


@pytest.mark.parametrize("role,field,value",[
    (0,"lot_size",25),(0,"underlying","BANKNIFTY"),(0,"effective_from","2026-11-03"),
    (0,"effective_to","2026-11-01"),(0,"expiry_date","2026-11-06"),
    (0,"symbol","OTHER"),(0,"tick_size","0.3"),(0,"tick_size","0"),
    (1,"strike","105"),(1,"option_type","PE"),(1,"lot_size",True),
    (1,"role","futures"),(1,"symbol","FUT"),
])
def test_bad_master(role,field,value):
    m=master()
    m["contracts"][role][field]=value
    with pytest.raises(VendorSampleBlocked):
        run(m=m)


@pytest.mark.parametrize("row",[
    O.replace(",5,6,5,",",5.01,6,5,"), O.replace(",50,100,200",",25,100,200"),
    O.replace("OPT,","OTHER,"), O.replace(",100,CE,",",105,CE,"),
])
def test_row_mismatch(row):
    with pytest.raises(VendorSampleBlocked):
        run(o=(row,))


@pytest.mark.parametrize("age",[-1,301,True,1.5])
def test_invalid_age(age):
    with pytest.raises(VendorSampleBlocked):
        run(max_completed_age_seconds=age)


def test_ambiguous_master():
    m=master()
    m["contracts"].append(dict(m["contracts"][1], symbol="ALIAS"))
    with pytest.raises(VendorSampleBlocked):
        run(m=m)
