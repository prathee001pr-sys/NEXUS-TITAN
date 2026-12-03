"""Monthly profile quality and missing volume regressions; no external calls."""
from dataclasses import replace
from datetime import date
import hashlib

import pytest

from nexus_titan.data.remote_history_inspection import (
    GitHubTextPartition,RemoteHistoryBlocked,audit_text_partition,
)
from nexus_titan.data.remote_history_descriptive import describe_pinned_session
from nexus_titan.data import remote_history_monthly as monthly

MONTH=date(2012,12,1)


def sample(symbol,days,*,volume=True):
    lines=[]
    for d,labels in days:
        for i,t in enumerate(labels):
            p=100+i%10
            lines.append(f"{symbol},{d},{t},{p},{p},{p},{p}"+(",10" if volume else "")+"\n")
    raw="".join(lines).encode("ascii")
    blob=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
    return GitHubTextPartition("owner/repo","a"*40,symbol+".txt",blob,len(raw),symbol),raw


def test_monthly_profile_excludes_incomplete_dates_and_no_overnight_returns():
    all_labels=monthly.EXPECTED_LABELS
    a=sample("NIFTY_F1",[("20121203",all_labels),("20121204",all_labels)])
    b=sample("BANKNIFTY_F1",[("20121203",all_labels),("20121204",all_labels[:-1]),
                              ("20121205",all_labels)])
    r=monthly.describe_month((a,b),month=MONTH)
    assert r["observed_dates"]==3 and r["matched_profile_dates"]==1 and r["excluded_dates"]==2
    assert r["paired_within_day_returns"]==374
    assert r["pooled_within_day_correlation"]==pytest.approx(1)
    assert r["dates"][1]["right_missing_expected_labels"]==1
    assert r["dates"][2]["left_missing_expected_labels"]==375
    assert r["calendar_coverage_verified"] is r["eligible_for_stage59"] is False


def test_two_complete_dates_exclude_overnight_changes():
    days=[("20121203",monthly.EXPECTED_LABELS),("20121204",monthly.EXPECTED_LABELS)]
    r=monthly.describe_month((sample("NIFTY_F1",days),sample("BANKNIFTY_F1",days)),month=MONTH)
    assert r["paired_within_day_returns"]==748 and r["matched_profile_dates"]==2


def test_no_complete_dates_does_not_fabricate_correlation():
    days=[("20121203",monthly.EXPECTED_LABELS[:-1])]
    r=monthly.describe_month((sample("NIFTY_F1",days),sample("BANKNIFTY_F1",days)),month=MONTH)
    assert r["matched_profile_dates"]==0 and r["pooled_within_day_correlation"] is None


def test_spot_seven_columns_missing_volume_not_zero():
    days=[("20121203",monthly.EXPECTED_LABELS)]
    a=sample("NIFTY",days,volume=False)
    b=sample("BANKNIFTY",days,volume=False)
    s=audit_text_partition(*a)
    assert s["rows_missing_volume"]==375 and s["rows_with_volume"]==0
    assert s["rows_missing_oi"]==375
    r=describe_pinned_session((a,b),session_date=date(2012,12,3))
    assert r["series"][0]["reported_volume_field_sum"] is None
    assert r["series"][0]["zero_reported_volume_rows"]==0
    assert monthly.describe_month((a,b),month=MONTH)["matched_profile_dates"]==1


def test_futures_missing_volume_remains_blocked():
    a=sample("NIFTY_F1",[("20121203",monthly.EXPECTED_LABELS)],volume=False)
    with pytest.raises(RemoteHistoryBlocked):
        audit_text_partition(*a)


@pytest.mark.parametrize("mode",["outside-month","duplicate","wrong-pair","different-revision","bad-date","tampered"])
def test_monthly_source_failures(mode):
    days=[("20121203",monthly.EXPECTED_LABELS)]
    a=sample("NIFTY_F1",days)
    b=sample("BANKNIFTY_F1",days)
    month=MONTH
    if mode=="outside-month":
        b=sample("BANKNIFTY_F1",[("20130103",monthly.EXPECTED_LABELS)])
    elif mode=="duplicate":
        b=a
    elif mode=="wrong-pair":
        b=sample("BANKNIFTY",days)
    elif mode=="different-revision":
        b=(replace(b[0],revision="b"*40),b[1])
    elif mode=="bad-date":
        month=date(2012,12,2)
    else:
        b=(b[0],b[1]+b"x")
    with pytest.raises(RemoteHistoryBlocked):
        monthly.describe_month((a,b),month=month)


def test_network_opt_in_and_pair_preflight(monkeypatch):
    days=[("20121203",monthly.EXPECTED_LABELS)]
    a=sample("NIFTY_F1",days)
    b=sample("BANKNIFTY_F1",days)
    calls=[]
    def fetch(s,*,allow_network):
        calls.append(s)
        assert allow_network is True
        return a[1] if s==a[0] else b[1]
    monkeypatch.setattr(monthly,"fetch_pinned_text",fetch)
    with pytest.raises(RemoteHistoryBlocked):
        monthly.fetch_and_describe_month((a[0],b[0]),month=MONTH,allow_network=1)
    with pytest.raises(RemoteHistoryBlocked):
        monthly.fetch_and_describe_month((a[0],a[0]),month=MONTH,allow_network=True)
    assert calls==[]
    assert monthly.fetch_and_describe_month((a[0],b[0]),month=MONTH,allow_network=True)["matched_profile_dates"]==1
    assert calls==[a[0],b[0]]
