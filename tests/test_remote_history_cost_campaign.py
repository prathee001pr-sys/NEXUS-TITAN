from datetime import date
from decimal import Decimal, localcontext
import json

import pytest

from test_remote_history_walkforward import pair, sample, MONTH
from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked
from nexus_titan.research import remote_history_cost_campaign as c


def month_data(month=7, n=5, scale=1):
    def rows(reverse=False):
        return [(f"2013{month:02}{i+1:02}", tuple((1000+month*100+i*17+(-1 if reverse else 1)*j)*scale
                for j in range(375))) for i in range(n)]
    return date(2013, month, 1), pair(rows(), rows(True))


def test_delayed_entry_nonoverlap_and_cash():
    prices = [Decimal(1000+i) for i in range(375)]
    with localcontext() as ctx:
        ctx.prec = 2
        report = c._daily(prices)
    assert report["SMA_5_10"][0:2] == [177, 177]
    assert report["CASH"] == [177, 0, 0]
    assert report["SMA_5_10"][2] > 0
    assert c._net(report["SMA_5_10"], 10) == report["SMA_5_10"][2]-177*10*c.UNIT
    # The first signal is positive, but a price jump before delayed entry
    # is not a realized gain. Cash remains zero under all assumed costs.
    p = [Decimal(i+100) for i in range(20)] + [Decimal(10000), Decimal(10000)]
    assert c._daily(p)["SMA_5_10"] == [1,1,0]


def test_adjacent_month_carry_and_gap_reset():
    r = c.run_cost_campaign((month_data(7), month_data(8)))
    assert r["evaluated_days"] == 7
    assert r["sessions"][5]["training_dates"] == [f"2013-07-{i:02}" for i in range(1,6)]
    assert r["series"][0]["selected"]["opportunities"] == 7*177
    assert r["series"][0]["cash"]["net_sum_microbps"] == {str(x):0 for x in c.COSTS}
    gap = c.run_cost_campaign((month_data(7), month_data(9)))
    assert gap["evaluated_days"] == 4
    assert gap["sessions"][5]["status"] == "WARMUP_ONLY"
    assert not r["real_fo_backtest_verified"] and not r["paper_order_authorized"]
    json.dumps(r, allow_nan=False)


def test_cash_selected_when_all_prior_returns_below_cost():
    a = [(f"201307{i+1:02}", tuple(100000+i*17+j for j in range(375))) for i in range(5)]
    r = c.run_cost_campaign(((MONTH, pair(a, sample(5, reverse=True))),))
    assert r["sessions"][3]["series"][0]["selected_rule"] == "CASH"
    assert r["series"][0]["selected"]["hypothetical_round_trips"] == 0
    assert r["series"][0]["baseline"]["net_sum_microbps"]["5"] < 0


def test_future_changes_cannot_change_current_selection():
    a,b = sample(),sample(reverse=True)
    before = c.run_cost_campaign(((MONTH,pair(a,b)),))
    a[3] = (a[3][0],tuple(reversed(a[3][1])))
    after = c.run_cost_campaign(((MONTH,pair(a,b)),))
    x,y = before["sessions"][3]["series"][0],after["sessions"][3]["series"][0]
    assert x["selected_rule"] == y["selected_rule"]
    assert x["training_net_microbps"] == y["training_net_microbps"]
    assert before["sessions"][3]["series"][1] == after["sessions"][3]["series"][1]


@pytest.mark.parametrize("months", [(), (month_data(8),month_data(7)), (month_data(7),month_data(7))])
def test_bad_campaign_order(months):
    with pytest.raises(RemoteHistoryBlocked):
        c.run_cost_campaign(months)


def test_tampered_pin_and_cross_month_duplicate():
    m,p = month_data()
    with pytest.raises(RemoteHistoryBlocked):
        c.run_cost_campaign(((m,((p[0][0],p[0][1]+b"x"),p[1])),))
    a,b = sample(4),sample(4,reverse=True)
    def scaled(rows):
        return [(d.replace("201307","201308"),tuple(x*2 for x in values)) for d,values in rows]
    r = c.run_cost_campaign(((MONTH,pair(a,b)),(date(2013,8,1),pair(scaled(a),scaled(b)))))
    assert all(s["status"] == "EXCLUDED_REPEATED_PRICE_PATH" for s in r["sessions"][4:])


def test_cli_rejects_bad_local_files(tmp_path):
    from pathlib import Path
    import subprocess,sys
    p = tmp_path/"bad.txt"
    p.write_bytes(b"bad")
    script = Path(__file__).resolve().parents[1]/"scripts/run_remote_history_cost_campaign.py"
    r = subprocess.run([sys.executable,str(script),"--pairs","jul2013-futures","--local-files",str(p),str(p)],
                       capture_output=True,text=True,timeout=15)
    assert r.returncode == 2 and json.loads(r.stdout)["status"] == "BLOCKED"
    assert p.read_bytes() == b"bad"
