from datetime import date
import hashlib
import math

import pytest

from nexus_titan.data import remote_history_descriptive as descriptive
from nexus_titan.data.remote_history_inspection import GitHubTextPartition, RemoteHistoryBlocked


DAY=date(2025,1,1)


def source(symbol,closes,*,labels=("09:16","09:17","09:18"),day="20250101"):
    raw="".join(f"{symbol},{day},{t},{p},{p},{p},{p},10\n"
                for t,p in zip(labels,closes)).encode("ascii")
    blob=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
    return GitHubTextPartition("owner/repo","a"*40,symbol+".txt",blob,len(raw),symbol),raw


def test_descriptive_values_and_exact_label_correlation():
    a=source("NIFTY_F1",(100,110,100))
    b=source("BANKNIFTY_F1",(200,220,200))
    report=descriptive.describe_pinned_session((a,b),session_date=DAY)
    s=report["series"][0]
    assert s["rows"]==3 and s["reported_volume_field_sum"]==30
    assert s["observed_high"]==110 and s["observed_low"]==100
    assert s["first_to_last_close_change_pct"]==0
    assert s["minute_log_return_sample_std_bps"]==pytest.approx(math.sqrt(2)*math.log(1.1)*10000)
    pair=report["pairs"][0]
    assert pair["paired_returns"]==2
    assert pair["pearson_log_return_correlation"]==pytest.approx(1)
    assert report["strategy_performance_verified"] is False
    assert report["paper_order_authorized"] is report["live_trading_authorized"] is False
    assert report["broker_orders_transmitted"]==0


def test_constant_series_has_undefined_correlation():
    report=descriptive.describe_pinned_session(
        (source("NIFTY_F1",(100,100,100)),source("BANKNIFTY_F1",(100,105,100))),session_date=DAY)
    assert report["series"][0]["minute_log_return_sample_std_bps"]==0
    assert report["pairs"][0]["pearson_log_return_correlation"] is None


@pytest.mark.parametrize("labels",[
    ("09:17","09:18","09:19"),("09:16","09:18","09:19"),("09:16","09:16","09:18"),
])
def test_misaligned_missing_and_duplicate_labels_block(labels):
    a=source("NIFTY_F1",(100,110,100))
    b=source("BANKNIFTY_F1",(100,110,100),labels=labels)
    with pytest.raises(RemoteHistoryBlocked):
        descriptive.describe_pinned_session((a,b),session_date=DAY)


def test_duplicate_source_and_tampered_bytes_block():
    a=source("NIFTY_F1",(100,110,100))
    with pytest.raises(RemoteHistoryBlocked):
        descriptive.describe_pinned_session((a,a),session_date=DAY)
    with pytest.raises(RemoteHistoryBlocked):
        descriptive.describe_pinned_session(((a[0],a[1].replace(b"110",b"111")),),session_date=DAY)


def test_too_short_or_wrong_session_block():
    a=source("NIFTY_F1",(100,110),labels=("09:16","09:17"))
    with pytest.raises(RemoteHistoryBlocked):
        descriptive.describe_pinned_session((a,),session_date=DAY)
    with pytest.raises(RemoteHistoryBlocked):
        descriptive.describe_pinned_session((a,),session_date=date(2025,1,2))


def test_fetch_opt_in_and_preflight_before_io(monkeypatch):
    a=source("NIFTY_F1",(100,110,100))
    calls=[]
    def fetch(spec,*,allow_network):
        calls.append(spec)
        assert allow_network is True
        return a[1]
    monkeypatch.setattr(descriptive,"fetch_pinned_text",fetch)
    for specs,opt in [((a[0],),False),((a[0],),1),((a[0],a[0]),True)]:
        with pytest.raises(RemoteHistoryBlocked):
            descriptive.fetch_and_describe_session(specs,session_date=DAY,allow_network=opt)
    assert calls==[]
    assert descriptive.fetch_and_describe_session((a[0],),session_date=DAY,allow_network=True)["series"][0]["rows"]==3
    assert calls==[a[0]]
