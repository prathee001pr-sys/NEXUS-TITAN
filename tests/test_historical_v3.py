import os
import pytest

os.environ.setdefault("LOKY_MAX_CPU_COUNT", "1")
np = pytest.importorskip("numpy")
pd = pytest.importorskip("pandas")
pytest.importorskip("sklearn")
pytest.importorskip("pyarrow")
from nexus_titan.historical_v3.data import validate, bars, matrix, check
from nexus_titan.historical_v3.learning import (
    features,
    EXT,
    bootstrap,
    consensus,
    holm,
    once,
    advanced,
    frozen,
)
from nexus_titan.historical_v3.derivatives import (
    parse_option,
    fee_schedule,
    size,
    read_member,
)
from nexus_titan.historical_v3.strategies import backtest, risk_filter, summary, rules
from nexus_titan.cost.charges import calculate_indian_trade_costs
from threadpoolctl import threadpool_limits


def fixture():
    rng = np.random.default_rng(5)
    c = 100 + np.cumsum(rng.normal(size=375) * 0.15)
    return pd.DataFrame(
        dict(
            date=pd.date_range("2020-09-23 09:15", periods=375, freq="min"),
            open=c,
            high=c + 0.5,
            low=c - 0.5,
            close=c,
            volume=0,
        )
    )


@pytest.mark.parametrize(
    "bad",
    [
        "missing",
        "infinite",
        "zero",
        "high",
        "offgrid",
        "duplicate",
        "conflict",
        "volume",
    ],
)
def test_invalid_session(bad):
    d = fixture()
    if bad == "missing":
        d = d.iloc[:-1]
    if bad == "infinite":
        d.loc[0, "low"] = np.inf
    if bad == "zero":
        d.loc[0, "low"] = 0
    if bad == "high":
        d.loc[0, "high"] = 1
    if bad == "volume":
        d.loc[0, "volume"] = -1
    if bad == "offgrid":
        d.loc[0, "date"] += pd.Timedelta(seconds=1)
    if bad in ("duplicate", "conflict"):
        d = pd.concat([d, d.iloc[:1]], ignore_index=True)
        if bad == "conflict":
            d.loc[375, "high"] += 1
    x, flags, m = validate(d)
    assert x.empty
    if bad == "conflict":
        assert m["conflict_rows"] == 2


def test_grids():
    d, flags, m = validate(fixture())
    assert m["sessions"] == 1 and len(d) == 375
    assert [len(bars(d, n)) for n in (1, 5, 15, 30, 60, 375)] == [375, 75, 25, 13, 7, 1]
    assert bars(d, 60).minutes.iloc[-1] == 15
    assert validate(fixture(), ["2020-09-24"])[0].empty
    assert str(d.index.tz) == "Asia/Kolkata"


def test_feature_and_signal_prefix():
    d = validate(fixture())[0]

    def build(d):
        return features(dict(NIFTY=d, BANKNIFTY=d, VIX=d), "NIFTY")

    base = build(d)
    a = dict(rules(matrix(d)))
    d.iloc[61:, :4] *= 1.8
    changed = build(d)
    np.testing.assert_allclose(base[EXT].iloc[0], changed[EXT].iloc[0])
    for k, x in rules(matrix(d)):
        np.testing.assert_array_equal(a[k][:, :62], x[:, :62])
    assert (base["at"] < base.resolved).all()


def test_no_negative_wrap():
    d = validate(fixture())[0]
    a = backtest(d, "test")
    d.iloc[-1, :4] *= 2
    b = backtest(d, "test")
    pd.testing.assert_frame_equal(
        a[a.start < 130].drop(columns=["exit", "gross"]),
        b[b.start < 130].drop(columns=["exit", "gross"]),
    )
    assert (a.start > 0).all() and (a.start < a.end).all() and (a.end <= 374).all()


def test_temporal_mismatch():
    d = validate(fixture())[0]
    with pytest.raises(ValueError):
        features(dict(NIFTY=d, BANKNIFTY=d, VIX=d.shift(1, freq="min")), "NIFTY")


def test_cash_and_cost():
    d = validate(fixture())[0]
    a = risk_filter(backtest(d, "test"))
    x = a.iloc[:1]
    r, _ = summary(x, d.index.normalize().unique(), 5)
    assert r["net_bps"] == pytest.approx(x.gross.iloc[0] - 10)
    with pytest.raises(ValueError):
        risk_filter(pd.concat([x, x], ignore_index=True))


def test_veto():
    x = pd.DataFrame(
        dict(
            strategy="x",
            day=1,
            start=[1, 5, 10],
            end=[3, 9, 20],
            gross=[-155, 900, 22],
            symbol="A",
        )
    )
    assert risk_filter(x).veto.tolist() == [False, True, True]


def test_legacy_slot_selection():
    d = pd.DataFrame(dict(day=[1, 1, 2, 2]))
    assert list(once(d, pd.Series([True, True, False, True]))) == [
        True,
        False,
        False,
        True,
    ]


def test_nested_purge_calibration_freeze():
    rng = np.random.default_rng(19)
    day = pd.bdate_range("2021-01-01", "2024-04-01", tz="Asia/Kolkata")
    f = pd.DataFrame(rng.normal(size=(len(day), len(EXT))), columns=EXT)
    for c in ("vix15", "peer15"):
        f[c] = rng.normal(size=len(day))
    f["symbol"] = "NIFTY"
    f["at"] = day
    f["day"] = day
    f["resolved"] = day + pd.Timedelta(hours=1)
    f["future"] = rng.normal(size=len(day)) * 45
    f["label"] = (f.future > 10).astype(int)
    f["year"] = day.year
    with threadpool_limits(1):
        a, folds, _ = advanced(f, 2024)
        hold = frozen(f)
        f.loc[f.year == 2024, "label"] = 1
        f.loc[f.year == 2024, "future"] = 10000
        b, _, _ = advanced(f, 2024)
        assert (folds.train_end < folds.validation_start).all()
        assert (a.advanced_train_end < a.calibration_start).all() and (
            a.calibration_end < a["at"]
        ).all()
        assert a.nested.between(0, 1).all()
        np.testing.assert_array_equal(a.nested, b.nested)
        np.testing.assert_array_equal(hold.equal, frozen(f).equal)


def test_adaptation_is_prior_only():
    n = 800
    rng = np.random.default_rng(910)
    at = pd.bdate_range("2021-01-01", periods=n)
    f = pd.DataFrame(
        dict(
            at=at,
            year=at.year,
            resolved=at + pd.Timedelta(hours=1),
            price=rng.random(n),
            cross=rng.random(n),
            volatility=rng.random(n),
            base=0.3,
            label=rng.integers(2, size=n),
            regime="normal",
        )
    )
    x = consensus(f)
    f.loc[f.year == 2024, "label"] = 1
    y = consensus(f)
    np.testing.assert_array_equal(x.adaptive, y.adaptive)
    np.testing.assert_array_equal(x.stacked, y.stacked)
    f.loc[0, "resolved"] = at[4]
    with pytest.raises(ValueError):
        consensus(f)


def test_stats():
    x = np.arange(80)
    assert bootstrap(x) == bootstrap(x)
    assert list(holm(pd.DataFrame({"p": [0.01, 0.04, 0.03]})).p_holm) == pytest.approx(
        [0.03, 0.06, 0.06]
    )


def test_contract():
    assert parse_option("NIFTY25JUN209400CE") == ("CE", 9400, "2020-06-25")
    assert parse_option("PE 10550") == ("PE", 10550, None)
    with pytest.raises(ValueError):
        parse_option("NIFTY_F1")
    with pytest.raises(ValueError):
        parse_option("CE 0000")


def test_fees():
    fee = fee_schedule("2020-09-23")
    a, b = [
        calculate_indian_trade_costs(side, 100, 75, "OPTIONS", fee)
        for side in ("BUY", "SELL")
    ]
    assert a.stt == 0 and b.stt == 3.75 and a.stamp_duty > 0 and b.stamp_duty == 0
    with pytest.raises(ValueError):
        fee_schedule("2021-01-01")


def test_archive_hash(tmp_path):
    p = tmp_path / "spot.zip"
    p.write_bytes(b"wrong")
    with pytest.raises(ValueError):
        check(p, "spot.zip")


def test_volume_margin():
    assert size(75, 2, 7500, 100, 100000, 1) == 75
    assert size(75, 2, 0, 100, 100000, 1) == 0
    assert size(75, 2, 75000, 100, 10, 1) == 0
    with pytest.raises(ValueError):
        size(75, 2, float("nan"), 100, 10, 1)


def test_no_volume_fabrication():
    with pytest.raises(ValueError):
        read_member(b"CE 10000,2020/09/23,09:15,100,100,100,100\n")
