from datetime import date
from decimal import Decimal, localcontext
import hashlib
import json

import pytest

from nexus_titan.data.remote_history_inspection import GitHubTextPartition, RemoteHistoryBlocked
from nexus_titan.data.remote_history_monthly import EXPECTED_LABELS
from nexus_titan.research import remote_history_walkforward as w

MONTH = date(2013, 7, 1)


def source(symbol, days):
    raw = "".join(f"{symbol},{day},{t},{p},{p},{p},{p},10\n"
                  for day, prices in days for t, p in zip(EXPECTED_LABELS, prices)).encode()
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    return GitHubTextPartition("owner/repo", "a"*40, symbol+".txt", blob, len(raw), symbol), raw


def sample(n=8, reverse=False):
    return [(f"201307{i+1:02}", tuple(1000+i*17+(-1 if reverse else 1)*j for j in range(375))) for i in range(n)]


def pair(a, b):
    return source("NIFTY_F1", a), source("BANKNIFTY_F1", b)


def test_common_opportunities_and_rolling_prior_window():
    r = w.walkforward_month(pair(sample(), sample(reverse=True)), month=MONTH)
    assert r["evaluated_days"] == 5
    assert r["sessions"][3]["training_dates"] == ["2013-07-01", "2013-07-02", "2013-07-03"]
    assert r["sessions"][-1]["training_dates"] == [f"2013-07-{i:02}" for i in range(3, 8)]
    for row in r["series"]:
        for key in ("selected", "baseline", "persistence"):
            assert row[key]["opportunities"] == row[key]["correct"] == 5*355
    assert all(s["series"][0]["selected_rule"] == "SMA_5_10" for s in r["sessions"][3:])
    assert not r["independent_holdout_verified"] and not r["real_fo_backtest_verified"]
    assert not r["paper_order_authorized"] and not r["live_trading_authorized"]
    json.dumps(r, allow_nan=False)


def test_current_and_future_targets_cannot_change_prior_selection():
    a, b = sample(), sample(reverse=True)
    original = w.walkforward_month(pair(a, b), month=MONTH)
    a[3] = (a[3][0], tuple(reversed(a[3][1])))
    a[7] = (a[7][0], tuple(reversed(a[7][1])))
    changed = w.walkforward_month(pair(a, b), month=MONTH)
    for i in range(4):
        old, new = original["sessions"][i], changed["sessions"][i]
        if i < 3:
            assert old == new
        else:
            for x, y in zip(old["series"], new["series"]):
                assert x["training_correct"] == y["training_correct"] and x["selected_rule"] == y["selected_rule"]
    # BANKNIFTY's selection uses only its own prior history.
    assert [s["series"][1] for s in original["sessions"][3:]] == [s["series"][1] for s in changed["sessions"][3:]]


def test_incomplete_and_scaled_duplicate_excluded_without_future_filtering():
    a, b = sample(), sample(reverse=True)
    a[2] = (a[2][0], tuple(p*2 for p in a[0][1]))
    b[4] = (b[4][0], b[4][1][:-1])
    r = w.walkforward_month(pair(a, b), month=MONTH)
    assert r["sessions"][0]["status"] == "WARMUP_ONLY"
    assert r["sessions"][2]["status"] == "EXCLUDED_REPEATED_PRICE_PATH"
    assert r["sessions"][4]["status"] == "EXCLUDED_INCOMPLETE_PROFILE"
    assert r["sessions"][5]["training_dates"] == ["2013-07-01", "2013-07-02", "2013-07-04"]
    assert r["evaluated_days"] == 3


def test_insufficient_history_and_flat_score():
    r = w.walkforward_month(pair(sample(3), sample(3, reverse=True)), month=MONTH)
    assert r["evaluated_days"] == 0 and r["status"] == "INSUFFICIENT_PRIOR_SESSIONS"
    assert r["series"][0]["selected"]["correctness_per_opportunity"] is None
    with localcontext() as ctx:
        ctx.prec = 2
        scores = w._score([Decimal("100.01")]*375)
    assert all(v == {"opportunities": 355, "calls": 0, "correct": 0} for v in scores.values())


def test_pin_and_network_fail_closed(monkeypatch):
    a, b = pair(sample(4), sample(4, reverse=True))
    with pytest.raises(RemoteHistoryBlocked):
        w.walkforward_month(((a[0], a[1]+b"\n"), b), month=MONTH)
    calls = []
    monkeypatch.setattr(w, "fetch_pinned_text", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(RemoteHistoryBlocked):
        w.fetch_and_walkforward_month((a[0], b[0]), month=MONTH, allow_network=1)
    assert not calls


def test_spot_pair_is_not_futures():
    with pytest.raises(RemoteHistoryBlocked, match="Futures label pair"):
        w.walkforward_month((source("NIFTY", sample(4)), source("BANKNIFTY", sample(4))), month=MONTH)


def test_prior_sessions_select_nonbaseline_and_keep_markets_separate():
    a = [(f"201307{i+1:02}", tuple(1000+i*17+min(j%10, 10-j%10) for j in range(375)))
         for i in range(5)]
    r = w.walkforward_month(pair(a, sample(5, reverse=True)), month=MONTH)
    day = r["sessions"][3]
    assert day["series"][0]["selected_rule"] == "PERSISTENCE"
    assert day["series"][0]["selected"]["correct"] > day["series"][0]["baseline"]["correct"]
    assert day["series"][1]["selected_rule"] == "SMA_5_10"


def test_cli_bad_local_files_block_without_writing(tmp_path):
    from pathlib import Path
    import subprocess
    import sys
    script = Path(__file__).resolve().parents[1] / "scripts/run_remote_history_walkforward.py"
    a, b = tmp_path/"left.txt", tmp_path/"right.txt"
    a.write_bytes(b"not pinned")
    b.write_bytes(b"not pinned")
    result = subprocess.run([sys.executable, str(script), "--pair", "dec2012-futures",
                             "--local-files", str(a), str(b)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 2 and json.loads(result.stdout)["status"] == "BLOCKED"
    assert a.read_bytes() == b.read_bytes() == b"not pinned"
    assert set(tmp_path.iterdir()) == {a, b}
