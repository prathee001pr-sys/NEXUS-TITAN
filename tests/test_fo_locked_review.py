import csv, io, json
from datetime import datetime, timedelta
import pytest
from scripts.import_fo_candles import convert
from scripts.fo_locked_review import freeze, score, review, digest, encode, evaluate
from scripts.run_fo_walkforward import prepare


def sample(folder, offset=0, fault="", unit="lots"):
    (folder / "contracts.csv").write_text(
        "id,underlying,expiry,side,strike,lot_size,tick_size\nA,NIFTY,2026-06-30,CE,22000,10,0.05\n"
    )
    plan = ["session,id"]
    for n in range(6):
        start = datetime(2026, 1, 5, 9, 15) + timedelta(days=offset + n + n // 5 * 2)
        day = start.date().isoformat()
        plan.append(day + ",A")
        rows = [
            [
                (start + timedelta(minutes=j)).isoformat() + "+05:30",
                100,
                101,
                99,
                100,
                1000,
                0,
            ]
            for j in range(375)
        ]
        if fault == "zero":
            rows[0][5] = 0
        if fault == "oi":
            rows[0][6] = -1
        if fault == "bool":
            rows[0][1] = True
        if fault == "float":
            rows[0][5] = 1.5
        if fault == "day":
            rows[0][0] = "2025-01-01T09:15:00+05:30"
        if fault == "gap":
            rows.pop()
        if fault == "mixed":
            rows[3], rows[4] = rows[4], rows[3]
        if fault == "duplicate":
            rows[4] = rows[3]
        if fault == "width":
            rows[2].pop()
        if fault != "ascending":
            rows.reverse()
        (folder / (day + "_A.json")).write_text(
            json.dumps(
                dict(
                    status="error" if fault == "error" else "success",
                    data=dict(candles=rows),
                )
            )
        )
    (folder / "calendar.csv").write_text("\n".join(plan) + "\n")
    path = folder / (str(offset) + ".zip")
    info = convert(
        folder,
        path,
        source="synthetic",
        volume_unit=unit,
        capital="3000000",
        spread="2",
        slip="0.05",
    )
    assert digest(path.read_bytes()) == info["sha256"]
    return path


@pytest.mark.parametrize(
    "fault", "zero oi bool float day gap mixed duplicate width error".split()
)
def test_fault(tmp_path, fault):
    with pytest.raises(ValueError):
        sample(tmp_path, fault=fault)
    assert not (tmp_path / "0.zip").exists()


@pytest.mark.parametrize("unit,amount", [("lots", "10000"), ("units", "1000")])
@pytest.mark.parametrize("order", ["ascending", "descending"])
def test_convert(tmp_path, unit, amount, order):
    raw = sample(tmp_path, unit=unit, fault=order).read_bytes()
    _, days = prepare(raw)
    assert next(csv.DictReader(io.StringIO(days[0][1].decode())))["volume"] == amount


def test_replay(tmp_path):
    a = sample(tmp_path)
    b = sample(tmp_path, 14)
    policy = freeze(evaluate(a))
    path = tmp_path / "locked.json"
    path.write_bytes(encode(policy))
    pin = digest(path.read_bytes())
    out = review(a, path, pin, b)
    assert out["cases"]["stress"]["no_trade"] == 5
    assert not out["blind_verified"] and not out["weight_change_authorized"]
    with pytest.raises(ValueError, match="overlapping"):
        review(a, path, pin, a)
    path.write_bytes(encode(policy | {"strategy": "ema"}))
    with pytest.raises(ValueError, match="digest"):
        review(a, path, pin, b)
    with pytest.raises(ValueError, match="replay"):
        review(a, path, digest(path.read_bytes()), b)


def test_fixed_choice(tmp_path):
    a = evaluate(sample(tmp_path))
    b = evaluate(sample(tmp_path, 14))
    for t in a["trials"]:
        t["scores"]["ema"]["stress"]["return_percent"] = 2
    policy = freeze(a)
    for t in b["trials"]:
        t["scores"]["sma"]["stress"]["return_percent"] = 90
        for case, n in [("base", 2), ("stress", -1)]:
            t["scores"]["ema"][case].update(total_trades=1, net_profit=n)
    out = score(policy, b)
    assert out["strategy"] == "ema" and out["stress_sign_flips"] == 5
    assert out["cases"]["stress"]["negative"] == 5
    b["manifest"]["source"] = "operator_history"
    with pytest.raises(ValueError):
        score(policy, b)
