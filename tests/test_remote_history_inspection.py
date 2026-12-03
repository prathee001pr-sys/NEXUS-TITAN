"""No network in CI: strict pin, shape, missing metadata and transport guards."""
from dataclasses import replace
from datetime import date
import hashlib
import io
from unittest.mock import patch

import pytest

from nexus_titan.data.remote_history_inspection import (
    GitHubTextPartition,RemoteHistoryBlocked,verify_bytes,fetch_pinned_text,audit_text_partition,
)

RAW=(b"NIFTY_F1,20130624,09:16,100,101,99,100,25\n"
     b"NIFTY_F1,20130624,09:18,100,101,99,100,50,0\n"
     b"NIFTY_F1,20130625,09:16,101,102,100,101,25\n")


def spec(raw=RAW):
    sha=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
    return GitHubTextPartition("owner/repo","a"*40,"2013/data.txt",sha,len(raw),"NIFTY_F1")


def test_date_filter_does_not_fabricate_oi_or_timestamp_meaning():
    r=audit_text_partition(spec(),RAW,session_date=date(2013,6,24))
    assert r["source_rows"]==3 and r["selected_rows"]==2
    assert r["rows_with_oi"]==r["rows_missing_oi"]==1
    assert r["within_day_missing_minutes"]==1
    assert r["selected_first_label"]=="2013-06-24T09:16:00"
    for k in ("eligible_for_stage59","license_verified","timestamp_semantics_verified",
              "contract_expiry_verified","exchange_history_authenticated","live_trading_authorized"):
        assert r[k] is False


@pytest.mark.parametrize("changes",[
    {"revision":"main"},{"path":"../x.txt"},{"path":"foo/%2e%2e/x.txt"},
    {"repository":"https://evil.test"},{"byte_count":True},{"byte_count":9000000},
    {"blob_sha1":"a"*39},{"symbol":"NIFTY_OPTION"},
])
def test_invalid_pins_rejected(changes):
    with pytest.raises(RemoteHistoryBlocked):
        replace(spec(),**changes)


@pytest.mark.parametrize("raw",[RAW+b"x",RAW.replace(b"100",b"200",1)])
def test_mutated_bytes_rejected(raw):
    with pytest.raises(RemoteHistoryBlocked):
        verify_bytes(spec(),raw)


@pytest.mark.parametrize("raw",[
    RAW+RAW,RAW.replace(b"09:18",b"09:16"),
    RAW.replace(b",101,99,",b",98,99,",1),
    RAW.replace(b",25\n",b",NaN\n",1),
    RAW.replace(b"20130624",b"20130231",1),
    RAW.replace(b"NIFTY_F1",b"BANKNIFTY_F1",1),
])
def test_bad_rows_block_even_with_correct_blob(raw):
    with pytest.raises(RemoteHistoryBlocked):
        audit_text_partition(spec(raw),raw)


def test_empty_date_selection_blocked():
    with pytest.raises(RemoteHistoryBlocked):
        audit_text_partition(spec(),RAW,session_date=date(2010,1,1))


def test_network_opt_in_required():
    with patch("nexus_titan.data.remote_history_inspection.http.client.HTTPSConnection") as factory:
        for flag in (False,1,None):
            with pytest.raises(RemoteHistoryBlocked):
                fetch_pinned_text(spec(),allow_network=flag)
        factory.assert_not_called()


class Response(io.BytesIO):
    status=200
    def getheader(self,key,default=None):
        return str(len(RAW)) if key=="Content-Length" else default


@pytest.mark.parametrize("status",[200,302,404])
def test_fixed_https_host_no_redirect(status):
    response=Response(RAW)
    response.status=status
    with patch("nexus_titan.data.remote_history_inspection.http.client.HTTPSConnection") as factory:
        conn=factory.return_value
        conn.getresponse.return_value=response
        if status==200:
            assert fetch_pinned_text(spec(),allow_network=True)==RAW
        else:
            with pytest.raises(RemoteHistoryBlocked):
                fetch_pinned_text(spec(),allow_network=True)
        assert factory.call_args.args==("raw.githubusercontent.com",443)
        assert conn.request.call_args.args==("GET",spec().request_path)
        conn.close.assert_called_once()
