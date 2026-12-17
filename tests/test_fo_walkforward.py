import csv, hashlib, io, json, math, zipfile
from datetime import date, datetime, timedelta
import pytest
from scripts.run_fo_walkforward import FIELDS, IST, prepare, walk
from scripts.research_worker_once import (
    ResearchQueue,
    ResearchWorker,
    ResearchReportStore,
    HANDLERS,
)


def fixture(fault="", side="CE", market="NIFTY", size=6):
    parts = {}
    dates = [date(2026, 1, 5) + timedelta(days=n // 5 * 7 + n % 5) for n in range(size)]
    contracts = [
        ["A", market, "2026-06-30", side, 0 if side == "FUT" else 22000, 10, "0.05"]
    ]
    plan = [[str(d), "A"] for d in dates]
    bars = []
    for i, d in enumerate(dates):
        start = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        for j in range(375):
            value = (22000 if side == "FUT" else 110) + round(
                12 * math.sin((i + j) / 8)
            )
            bars.append(
                [
                    "A",
                    (start + timedelta(minutes=j)).isoformat(),
                    value,
                    value + 1,
                    value - 1,
                    value,
                    100000,
                ]
            )
    if fault == "gap":
        bars.pop(10)
    if fault == "short":
        bars.pop()
    if fault == "duplicate":
        bars[1] = bars[0]
    if fault == "side":
        contracts[0][3] = "FUT"
    if fault == "unknown":
        bars[0][0] = "B"
    if fault == "volume":
        bars[0][-1] = 11
    if fault == "price":
        bars[0][3] = 2
    if fault == "tick":
        bars[0][2] = "110.01"
    if fault == "timezone":
        bars[0][1] = bars[0][1][:-6]
    if fault == "expiry":
        contracts[0][2] = "2026-01-01"
    if fault == "weekend":
        plan[0][0] = "2026-01-04"
    if fault == "repeat":
        plan[1] = plan[0]
    if fault == "mixed":
        contracts.append(["B", market, "2026-06-30", "PE", 22000, 10, "0.05"])
        plan[0][1] = "B"
    for name, rows in zip(FIELDS, (contracts, plan, bars)):
        stream = io.StringIO()
        stream.write(FIELDS[name] + "\n")
        csv.writer(stream).writerows(rows)
        parts[name] = stream.getvalue().encode()
    manifest = dict(
        source="synthetic",
        capital="3000000",
        spread_bps="2",
        slippage_per_side="0.05",
        timezone="Asia/Kolkata",
        timestamp_label="start",
        volume_unit="units",
        sha256={k: hashlib.sha256(v).hexdigest() for k, v in parts.items()},
    )
    if fault == "hash":
        parts["minutes.csv"] += b" "
    if fault == "cost":
        manifest["spread_bps"] = "0"
    if fault == "permission":
        manifest["live_trading_authorized"] = True
    if fault == "lots":
        manifest["volume_unit"] = "lots"
    if fault == "extra":
        parts["../extra"] = b"1"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest))
        for k, v in parts.items():
            z.writestr(k, v)
    return out.getvalue()


@pytest.mark.parametrize(
    "fault",
    "gap short duplicate side unknown volume price tick timezone expiry weekend repeat mixed hash cost permission lots extra".split(),
)
def test_reject(fault):
    with pytest.raises(ValueError):
        prepare(fixture(fault))


@pytest.mark.parametrize(
    "side,market", [("CE", "NIFTY"), ("PE", "BANKNIFTY"), ("FUT", "NIFTY")]
)
def test_pipeline(tmp_path, side, market):
    src = tmp_path / "test.zip"
    src.write_bytes(fixture(side=side, market=market))
    q = ResearchQueue(tmp_path / "queue")
    w = ResearchWorker(
        q, {"history": src}, HANDLERS, ResearchReportStore(tmp_path / "reports")
    )
    job = q.submit("fo_walkforward", "history", "test", pin=w._digest(src))
    assert w.run_once()["result_committed"]
    assert q.status(job)["state"] == "succeeded"
    r = w.report_for(job)
    assert r["manifest"]["source"] == "synthetic"
    assert len(r["trials"]) == 6 and len(r["analysis"]["folds"]) == 2
    assert r["analysis"] == walk(r["trials"])
    assert not r["real_market_data_verified"] and not r["paper_order_authorized"]
    assert not r["live_trading_authorized"] and not r["weight_change_authorized"]
    assert all(t["bars"] == 375 and t["contract"]["side"] == side for t in r["trials"])


def test_isolation():
    def scores(n):
        return {
            k: {c: dict(return_percent=n, net_profit=n) for c in ("base", "stress")}
            for k in "abcdefgh"
        }

    trials = [dict(session=str(i), scores=scores(-1)) for i in range(6)]
    assert walk(trials)["abstentions"] == 2
    for t in trials[:3]:
        t["scores"] = scores(1)
    trials[3]["scores"]["h"]["stress"]["return_percent"] = 1000
    trials[4]["scores"]["g"]["stress"]["return_percent"] = 5000
    r = walk(trials)["folds"]
    assert [x["strategy"] for x in r] == ["a", "h"]
    assert r[0]["excluded"] == "3" and r[0]["stress"]["net_profit"] == -1
    trials[5]["scores"] = scores(500)
    assert walk(trials)["folds"][0] == r[0]


def test_pack(tmp_path):
    from scripts.pack_fo_history import pack

    with zipfile.ZipFile(io.BytesIO(fixture())) as z:
        for name in FIELDS:
            (tmp_path / name).write_bytes(z.read(name))

    def make(name):
        return pack(tmp_path, tmp_path / name, "synthetic", "3000000", "2", "0.05")

    assert make("one.zip") == make("two.zip")
    with pytest.raises(FileExistsError):
        make("one.zip")
    (tmp_path / "minutes.csv").write_text("timestamp,price\n")
    with pytest.raises(ValueError):
        make("bad.zip")
    assert not (tmp_path / "bad.zip").exists()


@pytest.mark.parametrize("side", ["CE", "PE", "FUT"])
def test_cost_audit_reconciles(side):
    from scripts.fo_signal_cost_audit import audit

    r = audit(fixture(side=side))
    assert r["buys"] > 0 and r["dates_before_cost_schedule"] == 6
    assert not any(
        r[k]
        for k in (
            "market_data_verified",
            "live_trading_authorized",
            "paper_order_authorized",
            "cost_schedule_verified",
        )
    )
    for name, phases in r["phases"].items():
        assert len(phases) == 6
        assert (
            sum(p["original"]["trades"] for p in phases)
            + sum(r["rejections"][name].values())
            == r["buys"]
        )
        for idx, p in enumerate(phases):
            for rule, v in p.items():
                assert v["trades"] <= p["original"]["trades"]
                assert v["net"] == pytest.approx(
                    v["gross"] - v["fees"] - v["impact"], abs=0.021
                )
                if name == "friction":
                    assert v["net"] <= r["phases"]["base"][idx][rule]["net"]


@pytest.mark.parametrize("fault", ["gap", "short", "duplicate", "side"])
def test_cost_audit_reject(fault):
    from scripts.fo_signal_cost_audit import audit

    with pytest.raises(ValueError):
        audit(fixture(fault))


def test_cost_cli(tmp_path, monkeypatch):
    import sys
    from scripts.fo_signal_cost_audit import main

    src = tmp_path / "fixture.zip"
    src.write_bytes(fixture())
    out = tmp_path / "out.json"
    monkeypatch.setattr(sys, "argv", ["run", str(src), str(out)])
    main()
    assert (
        json.loads(out.read_text())["archive_sha256"]
        == hashlib.sha256(src.read_bytes()).hexdigest()
    )
    with pytest.raises(FileExistsError):
        main()


def test_relabelled_price_paths():
    from scripts.fo_signal_cost_audit import audit

    a = audit(fixture())
    b = audit(fixture(side="FUT", market="BANKNIFTY"))
    assert a["archive_sha256"] != b["archive_sha256"]
    assert a["session_relative_ohlc_sha256"] == b["session_relative_ohlc_sha256"]
