from datetime import date
from decimal import Decimal, localcontext
import hashlib

import pytest

from nexus_titan.data.remote_history_inspection import GitHubTextPartition, RemoteHistoryBlocked
from nexus_titan.data.remote_history_monthly import EXPECTED_LABELS
from nexus_titan.research import remote_history_directional as d

MONTH=date(2013,7,1)


def source(symbol,days):
    raw="".join(f"{symbol},{day},{t},{p},{p},{p},{p},10\n"
                for day,prices in days for t,p in zip(EXPECTED_LABELS,prices)).encode()
    blob=hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
    return GitHubTextPartition("owner/repo","a"*40,symbol+".txt",blob,len(raw),symbol),raw


@pytest.mark.parametrize("prices,expected",[
    (tuple(range(100,475)),1.0),
    (tuple(range(475,100,-1)),1.0),
    ((100,)*375,None),
],ids=("up","down","flat"))
def test_fixed_rule_known_direction_and_neutral(prices,expected):
    pairs=tuple(source(s,[("20130701",prices)]) for s in ("NIFTY_F1","BANKNIFTY_F1"))
    report=d.diagnose_month(pairs,month=MONTH)
    assert report["matched_dates"]==1
    for row in report["series"]:
        assert row["candidate_labels"]==365
        assert row["hit_rate"]==expected
        assert row["neutral_signals"]==(365 if expected is None else 0)
    assert report["strategy_promotion_authorized"] is False
    assert report["independent_holdout_verified"] is False


def test_daily_reset_incomplete_profile_and_no_overnight_target():
    rising=tuple(range(100,475))
    a=source("NIFTY_F1",[("20130701",rising),("20130702",rising),("20130703",rising)])
    b=source("BANKNIFTY_F1",[("20130701",rising),("20130702",rising),("20130703",rising[:-1])])
    r=d.diagnose_month((a,b),month=MONTH)
    assert (r["matched_dates"],r["excluded_dates"])==(2,1)
    assert r["series"][0]["candidate_labels"]==730
    assert r["series"][0]["correct_directions"]==730


def test_future_target_changes_only_outcome_not_origin_prediction():
    prices=[Decimal(x) for x in range(100,110)]
    up=tuple(zip(EXPECTED_LABELS,prices+[Decimal(110)]))
    down=tuple(zip(EXPECTED_LABELS,prices+[Decimal(90)]))
    assert d._score(up)["directional_predictions"]==d._score(down)["directional_predictions"]==1
    assert d._score(up)["correct_directions"]==1
    assert d._score(down)["correct_directions"]==0


def test_exact_tie_and_decimal_context():
    prices=[Decimal("101.01")]*11
    with localcontext() as ctx:
        ctx.prec=2
        result=d._score(tuple(zip(EXPECTED_LABELS,prices)))
    assert result["neutral_signals"]==1 and result["directional_predictions"]==0


def test_flat_target_is_a_miss():
    prices=[Decimal(x) for x in range(100,110)]+[Decimal(109)]
    r=d._score(tuple(zip(EXPECTED_LABELS,prices)))
    assert r["directional_predictions"]==r["flat_target_misses"]==1
    assert r["correct_directions"]==r["persistence_correct"]==0


def test_network_denied_before_fetch(monkeypatch):
    calls=[]
    monkeypatch.setattr(d,"fetch_pinned_text",lambda *a,**k:calls.append(a))
    with pytest.raises(RemoteHistoryBlocked):
        d.fetch_and_diagnose_month((),month=MONTH,allow_network=1)
    assert not calls
