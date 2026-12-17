import pytest
from scripts import agent_selective_review as m


def trial(monkeypatch, labels):
    rows = m.synthetic(32, "UP")

    def events(_):
        for i, label in enumerate(labels):
            yield dict(
                side="BUY", at=rows[i]["timestamp"], outcome=label, follow_through=False
            )

    monkeypatch.setattr(m, "observations", events)
    return list(m.decisions(rows))


def test_lag_and_cold_start(monkeypatch):
    out = trial(monkeypatch, ["wrong"] * 100)
    assert all(e["adaptive"] for e in out[:30])
    assert all(not e["adaptive"] for e in out[30:])
    assert [e["prior"] for e in out] == [min(i // 5, 12) for i in range(100)]


@pytest.mark.parametrize("label", ["flat", "correct"])
def test_recovery(monkeypatch, label):
    out = trial(monkeypatch, ["wrong"] * 30 + [label] * 100)
    assert out[-1]["adaptive"] == (label == "correct")
    assert out[-1]["prior"] == (6 if label == "flat" else 12)


def test_lane_isolation(monkeypatch):
    out = trial(monkeypatch, ["wrong", "correct", "correct", "correct", "correct"] * 10)
    assert [e["adaptive"] for e in out[-5:]] == [False, True, True, True, True]


def test_no_future(monkeypatch):
    a = trial(monkeypatch, ["wrong"] * 80)
    b = trial(monkeypatch, ["wrong"] * 30 + ["correct"] * 50)
    assert [x["errors"] for x in a[:35]] == [x["errors"] for x in b[:35]]
    assert a[35]["errors"] != b[35]["errors"]


@pytest.mark.parametrize("regime", m.REGIMES)
def test_balance_and_reset(regime):
    rows = m.synthetic(102, regime)
    r = m.audit([("a", m.synthetic(103, "DOWN")), ("b", rows)])
    assert r["sessions"][1]["scores"] == m.audit([("b", rows)])["scores"]
    assert not r["live_trading_authorized"] and not r["paper_order_authorized"]
    scores = r["scores"]
    assert (
        scores["original"]["calls"]
        >= scores["adaptive"]["calls"]
        >= scores["follow_through"]["calls"]
    )
    for policy, v in scores.items():
        assert v["correct"] + v["correct_lost"] == scores["original"]["correct"]
        assert v["wrong"] + v["wrong_avoided"] == scores["original"]["wrong"]
        assert v["calls"] == sum(l[policy]["calls"] for l in r["lanes"])


def test_duplicate():
    rows = m.synthetic(2, "UP")
    with pytest.raises(ValueError):
        m.audit([("a", rows), ("b", rows)])


@pytest.mark.parametrize("side,regime,step", [("BUY", "UP", -1), ("SELL", "DOWN", 1)])
def test_reversal_exact_window(monkeypatch, side, regime, step):
    rows = m.synthetic(1, regime)
    for i in range(20, 23):
        rows[i]["close"] = rows[i - 1]["close"] + step

    def events(_):
        for i in [21, 22]:
            yield dict(
                side=side,
                at=rows[i]["timestamp"],
                outcome="wrong",
                follow_through=False,
            )

    monkeypatch.setattr(m, "observations", events)
    assert [e["reversal"] for e in m.decisions(rows)] == [True, False]
