import json
import sys
import pytest
from scripts import agent_breakout_review as a


@pytest.mark.parametrize("regime,side", [("UP", "BUY"), ("DOWN", "SELL")])
def test_boundary_and_trap(regime, side):
    bars = a.synthetic(43100, regime)
    e = next(x for x in a.observations(bars) if x["kind"] == "closed_outside")
    assert e["side"] == side
    i = next(i for i, b in enumerate(bars) if b["timestamp"] == e["at"])
    bars[i + 5].update(
        close=e["level"],
        low=min(bars[i + 5]["low"], e["level"]),
        high=max(bars[i + 5]["high"], e["level"]),
    )
    after = next(x for x in a.observations(bars[: i + 6]) if x["at"] == e["at"])
    assert after["failed"] and after["outcome"] == "wrong"
    assert all(after[k] == e[k] for k in a.POLICIES)
    bars[i]["close"] = e["level"]
    assert a.classify(bars[i - 19 : i + 1], side)[0] == "wick_only"


@pytest.mark.parametrize("issue", ["gap", "duplicate", "naive", "midnight", "short"])
def test_bad_inputs(issue):
    b = a.synthetic(9, "UP")
    if issue == "gap":
        del b[11]
    if issue == "duplicate":
        b[11] = b[10]
    if issue == "naive":
        b[0]["timestamp"] = "2025-01-01T03:45:00"
    if issue == "midnight":
        for i, row in enumerate(b):
            row["timestamp"] = (
                a.datetime(2025, 1, 1, 23, tzinfo=a.IST) + i * a.MINUTE
            ).isoformat()
    if issue == "short":
        b = b[:24]
    with pytest.raises(ValueError):
        list(a.observations(b))


def test_partition():
    b = a.synthetic(90, "HIGH_VOL")
    with pytest.raises(ValueError):
        a.review([("a", b), ("b", b)])
    r = a.review([("a", b)])
    assert not r["live_trading_authorized"] and not r["paper_order_authorized"]
    assert len(r["consensus_probes"]) == 20
    for k, v in r["total"].items():
        assert v["calls"] == v["correct"] + v["wrong"] + v["flat"]
        assert v["wrong"] + v["wrong_avoided"] == r["total"]["original"]["wrong"]
        assert v["correct"] + v["correct_lost"] == r["total"]["original"]["correct"]
        assert v["calls"] == sum(r["groups"][s][k]["calls"] for s in ("BUY", "SELL"))


def test_cli(tmp_path, monkeypatch):
    out = tmp_path / "out.json"
    monkeypatch.setattr(a, "REGIMES", ["RANGE"])
    monkeypatch.setattr(sys, "argv", ["review", "--output", str(out)])
    a.main()
    assert json.loads(out.read_text())["source"] == "synthetic"
    with pytest.raises(FileExistsError):
        a.main()
