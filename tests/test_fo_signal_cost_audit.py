from decimal import Decimal as D
import pytest
from scripts.fo_signal_cost_audit import trade, fill, summarize


def rows():
    return [
        dict(
            open=str(100 + i * i),
            lot_size="10",
            side="CE",
            capital="100000",
            slippage_per_side="0.01",
            spread_bps="1",
            volume="5000",
        )
        for i in range(20)
    ]


@pytest.mark.parametrize("buy,price", [(True, "100.05"), (False, "99.95")])
def test_rounding(buy, price):
    assert fill(D(100), D(".05"), D(1), D(".01"), 1, buy) == D(price)


def test_invalid_sell():
    with pytest.raises(ValueError):
        fill(D(1), D(".05"), D(1), D(1), 1, False)


def test_time_and_fees():
    r = rows()
    t = D(".05")
    base = trade(r, 6, t, "base")
    assert base["gross"] == (12**2 - 7**2) * 10
    assert trade(r, 6, t, "delay")["gross"] == (13**2 - 8**2) * 10
    assert base["fees"] > 0 and base["impact"] > 0
    assert trade(r, 14, t, "base") == "end"
    r[7]["volume"] = "0"
    assert trade(r, 6, t, "base") == base


def test_liquidity_gate():
    r = rows()
    t = D(".05")
    r[2]["volume"] = "4990"
    assert trade(r, 6, t, "thin") == "volume"
    assert isinstance(trade(r, 6, t, "base"), dict)
    r[6]["capital"] = "1490"
    assert trade(r, 6, t, "base") == "capital"


def test_drawdown():
    s = summarize(
        [
            dict(net=D(n), gross=D(n), fees=D(0), impact=D(0))
            for n in (-3, 10, -5, -2, 1)
        ]
    )
    assert s["closed_drawdown"] == 7 and s["net"] == 1 and s["wins"] == 2
