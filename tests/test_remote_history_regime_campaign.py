import json
from decimal import Decimal, localcontext

import pytest

from test_remote_history_walkforward import pair, sample, MONTH
from test_remote_history_cost_campaign import month_data
from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked
from nexus_titan.research import remote_history_regime_campaign as r


def test_trend_common_slots_and_hold_lengths():
    with localcontext() as ctx:
        ctx.prec = 2
        scores, regimes = r._daily([Decimal(1000+i) for i in range(375)])
    assert regimes == dict(TREND=11, RANGE=0, MIXED=0)
    assert all(v[0] == 11 for v in scores.values())
    assert scores["CASH"] == [11, 0, 0]
    assert scores["RANGE_H30"] == [11, 0, 0]
    assert scores["TREND_H30"][2] > scores["TREND_H15"][2] > scores["TREND_H5"][2] > 0


def test_range_and_flat_regimes():
    scores, regimes = r._daily([1000+i%2 for i in range(375)])
    assert regimes["RANGE"] == 11
    assert scores["TREND_H5"][1] == 0
    assert scores["RANGE_H5"][1] == 11
    flat, _ = r._daily([1000]*375)
    assert all(v == [11, 0, 0] for v in flat.values())


def test_delayed_entry_excludes_pre_entry_jump():
    p = list(range(100,130)) + [10000]*31
    scores, _ = r._daily(p)
    assert scores["TREND_H30"] == [1, 1, 0]


def test_selection_gates_and_stress():
    def window(trips, gross):
        scores = {n: [11, 0, 0] for n, _ in r.RULES}
        scores["TREND_H30"] = [11, trips, gross]
        return [(str(i), (scores, scores)) for i in range(5)]
    assert r._choose(window(2, 12*r.UNIT), 0)[0] == "CASH"
    assert r._choose(window(1, 100*r.UNIT), 0)[0] == "CASH"
    assert r._choose(window(2, 22*r.UNIT), 0)[0] == "TREND_H30"


def test_prior_selection_and_matched_baseline():
    a, b = sample(8), sample(8, reverse=True)
    x = r.run_regime_campaign(((MONTH, pair(a,b)),))
    assert x["evaluated_days"] == 3
    assert x["sessions"][5]["training_dates"] == [f"2013-07-{i:02}" for i in range(1,6)]
    assert x["sessions"][5]["series"][0]["selected_rule"] == "SMA_5_10_H30"
    assert x["series"][0]["selected"]["opportunities"] == 33
    a[5] = (a[5][0], tuple(reversed(a[5][1])))
    y = r.run_regime_campaign(((MONTH, pair(a,b)),))
    before, after = x["sessions"][5]["series"][0], y["sessions"][5]["series"][0]
    assert before["selected_rule"] == after["selected_rule"] and before["training"] == after["training"]
    assert x["sessions"][5]["series"][1] == y["sessions"][5]["series"][1]
    assert not x["paper_order_authorized"] and not x["independent_holdout_verified"]
    json.dumps(x, allow_nan=False)


def test_month_gap_and_bad_pin():
    x = r.run_regime_campaign((month_data(7, n=6),month_data(8, n=6)))
    assert x["evaluated_days"] == 7
    y = r.run_regime_campaign((month_data(7, n=6),month_data(9, n=6)))
    assert y["evaluated_days"] == 2
    m,p = month_data(7)
    with pytest.raises(RemoteHistoryBlocked):
        r.run_regime_campaign(((m,((p[0][0],p[0][1]+b"x"),p[1])),))


def test_cli_blocks_unpinned_bytes(tmp_path):
    import subprocess, sys
    from pathlib import Path
    p=tmp_path/"bad.txt"
    p.write_bytes(b"not pinned")
    script=Path(__file__).resolve().parents[1]/"scripts/run_remote_history_regime_campaign.py"
    out=subprocess.run([sys.executable,str(script),"--pairs","jul2013-futures","--local-files",str(p),str(p)],capture_output=True,text=True,timeout=15)
    assert out.returncode == 2 and json.loads(out.stdout)["status"] == "BLOCKED"
    assert p.read_bytes() == b"not pinned"
