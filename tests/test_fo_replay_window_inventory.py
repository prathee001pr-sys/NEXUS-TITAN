"""Private source shape discovery, with no market or strategy approval."""
from pathlib import Path
import runpy

import pytest

from nexus_titan.data.fo_session_pair_audit import discover_replay_windows
from nexus_titan.data.fo_vendor_sample_screen import VendorSampleBlocked
from nexus_titan.data.fo_prepare_intake import prepare_fo_intake

inputs=runpy.run_path(str(Path(__file__).parent/"test_fo_prepare_intake.py"))["inputs"]


def discover(a,**kw):
    return discover_replay_windows(a["futures"],a["options"],a["master"],
        futures_mapping=a["futures_mapping"],options_mapping=a["options_mapping"],
        session_date=a["session_date"],underlying=a["underlying"],**kw)


def test_discovered_window_matches_existing_preparation():
    a=inputs()
    report=discover(a)
    assert report["matching_two_minute_pair_windows"]==1
    w=report["windows"][0]
    assert w["entry_at"]==a["plan"]["entry_at"]
    assert w["exit_at"]==a["plan"]["exit_at"]
    assert w["ce_symbol"]==a["plan"]["option_symbol"]
    assert w["pe_symbol"]=="PUT"
    assert report["directional_cases_with_one_lot_displayed_depth"]==2
    assert report["preparation_prerequisites_complete"] is False
    assert report["live_trading_authorized"] is False
    assert len(prepare_fo_intake(**a))==9


def test_missing_companion_never_fabricated():
    a=inputs()
    a["options"]=b"".join(x for x in a["options"].splitlines(keepends=True) if b",PUT," not in x)
    report=discover(a)
    assert report["matching_two_minute_pair_windows"]==0
    assert report["incomplete_pair_timestamps"]==2


def test_zero_depth_not_reported_as_one_lot():
    a=inputs()
    a["options"]=a["options"].replace(b",100,200\n",b",0,0\n")
    report=discover(a)
    assert report["matching_two_minute_pair_windows"]==1
    assert report["directional_cases_with_one_lot_displayed_depth"]==0
    assert report["directional_cases_with_insufficient_displayed_depth"]==2


def test_nonminute_rows_are_not_rounded_to_minute():
    a=inputs()
    a["options"]=a["options"].replace(b"09:16:00",b"09:16:01")
    report=discover(a)
    assert report["nonminute_option_rows_excluded"]==2
    assert report["matching_two_minute_pair_windows"]==0


def test_bounded_output_keeps_exact_window_count():
    a=inputs()
    a["futures"]+=a["futures"].splitlines(keepends=True)[-1].replace(b"09:16",b"09:17")
    a["options"]+=b"".join(x.replace(b"09:17",b"09:18") for x in a["options"].splitlines(keepends=True)[-2:])
    result=discover(a,limit=1)
    assert result["matching_two_minute_pair_windows"]==2
    assert result["windows_returned"]==result["windows_omitted"]==1
    assert result["windows"][0]["entry_at"]==a["plan"]["entry_at"]


@pytest.mark.parametrize("limit",[True,0,501],ids=("bool","zero","oversize"))
def test_invalid_output_limit_denied(limit):
    with pytest.raises(VendorSampleBlocked):
        discover(inputs(),limit=limit)
