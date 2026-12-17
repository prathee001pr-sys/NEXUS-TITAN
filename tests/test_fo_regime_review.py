import pytest
from scripts.fo_regime_review import classify, simulate, checkpoint, LearningStore


def trial(i):
    s = dict(
        net_profit=10,
        return_percent=1,
        total_trades=1,
        total_fees=2,
        max_drawdown_percent=1,
        rejected_for_risk_count=0,
    )
    return dict(
        session=f"2026-01-{i:02}",
        regime="up",
        contract=dict(
            underlying="NIFTY",
            side="CE",
            capital="3000000",
            spread_bps="2",
            slippage_per_side="0.05",
        ),
        scores={k: dict(base=s.copy(), stress=s.copy()) for k in "abcdefgh"},
    )


@pytest.fixture
def bundles():
    return [
        dict(
            trials=[trial(i) for i in range(n, n + 6)],
            manifest=dict(source="synthetic"),
            source_sha256=str(n) * 64,
        )
        for n in (1, 7)
    ]


@pytest.mark.parametrize(
    "values,expected",
    [
        (range(1, 376), "up"),
        (range(375, 0, -1), "down"),
        ([2] * 375, "flat"),
        ([1, 2] * 187 + [1], "range"),
    ],
)
def test_regime(values, expected):
    assert classify(list(values)) == expected


@pytest.mark.parametrize("x", [0, -1, float("nan"), float("inf")])
def test_price(x):
    with pytest.raises(ValueError):
        classify([2] * 374 + [x])


@pytest.mark.parametrize("idx", [1, 2, 3, 4, 5])
def test_current_and_future_cannot_change_decision(bundles, idx):
    a, b = bundles
    original = simulate(a, b)
    for t in b["trials"][idx:]:
        t["regime"] = "down"
        t["scores"]["h"]["stress"].update(return_percent=500, net_profit=500)
    new = simulate(a, b)
    assert new["journal"][: idx - 1] == original["journal"][: idx - 1]
    assert (
        new["journal"][idx - 1]["decision"] == original["journal"][idx - 1]["decision"]
    )


def test_gap_not_used(bundles):
    a, b = bundles
    before = simulate(a, b)
    b["trials"][0]["regime"] = "down"
    b["trials"][0]["scores"]["h"]["stress"]["return_percent"] = 900
    assert simulate(a, b) == before


def test_pause_and_recovery(bundles):
    a, b = bundles
    b["trials"][1]["scores"]["a"]["stress"].update(net_profit=-5, return_percent=-1)
    r = simulate(a, b)
    assert [x["decision"]["choices"]["guarded"] for x in r["journal"]] == [
        "a",
        None,
        None,
        "b",
        "b",
    ]
    assert r["summary"]["guarded"]["base"]["traded_sessions"] == 3
    assert len(r["strategy_cards"]) == 8


def test_matching_history(bundles):
    a, b = bundles
    for t in a["trials"]:
        t["regime"] = "down"
    r = simulate(a, b)
    assert r["journal"][0]["decision"]["reasons"]["regime"] == "prior_down"
    assert r["journal"][1]["decision"]["matches"] == 0
    assert r["journal"][1]["decision"]["choices"]["regime"] == "a"


def test_memory_replay(tmp_path, bundles):
    a, b = bundles
    b["trials"][1]["scores"]["a"]["stress"].update(net_profit=-5, return_percent=-1)
    r = simulate(a, b)
    db = tmp_path / "diag.sqlite"
    assert checkpoint(LearningStore(db), r) == 4
    assert checkpoint(LearningStore(db), r) == 0
    assert not any(r[k] for k in r if k.endswith("_authorized"))


@pytest.mark.parametrize("fault", ["duplicate", "overlap", "cohort"])
def test_scope(bundles, fault):
    a, b = bundles
    if fault == "duplicate":
        b["trials"][3]["session"] = b["trials"][2]["session"]
    elif fault == "overlap":
        b["trials"][0]["session"] = a["trials"][-1]["session"]
    else:
        b["manifest"]["source"] = "operator_history"
    with pytest.raises(ValueError):
        simulate(a, b)
