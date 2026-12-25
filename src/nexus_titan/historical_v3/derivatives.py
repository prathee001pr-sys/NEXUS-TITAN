"""Zenodo 10899828 intake. No archive member is executed or extracted by path."""

import calendar
import hashlib
import io
import json
import re
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile

from .data import ARCHIVES, TZ, check, dump, ohlc_ok, sha

COLS = [
    "instrument",
    "day",
    "time",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "extra_unverified",
]


def members(z):
    for i in z.infolist():
        if i.is_dir():
            continue
        if i.file_size > 150_000_000 or i.flag_bits & 1:
            raise ValueError("archive size/permission")
        yield i.filename


def nested(z, n):
    return ZipFile(io.BytesIO(z.read(n)))


def parse_option(raw):
    s = raw.upper().replace(" ", "")
    m = re.fullmatch(r"(CE|PE)(\d{4,5})", s)
    if m and int(m[2]) > 0:
        return m[1], int(m[2]), None
    m = re.fullmatch(r"NIFTY(?:(\d{2}[A-Z]{3}\d{2}))?(\d{4,5})(CE|PE)", s)
    if not m or int(m[2]) <= 0:
        raise ValueError("unrecognized option " + s[:50])
    return (
        m[3],
        int(m[2]),
        datetime.strptime(m[1], "%d%b%y").date().isoformat() if m[1] else None,
    )


def read_member(raw):
    import pandas as pd

    if raw.splitlines()[0].count(b",") not in (7, 8):
        raise ValueError("unexpected row width")
    d = pd.read_csv(
        io.BytesIO(raw), header=None, names=COLS, encoding="ascii", index_col=False
    )
    if d.instrument.nunique(dropna=False) != 1:
        raise ValueError("mixed identity")
    t = pd.to_datetime(
        d.day + " " + d.time, format="%Y/%m/%d %H:%M", errors="raise"
    ).dt.tz_localize(TZ)
    if t.isna().any():
        raise ValueError("missing date")
    d.index = pd.DatetimeIndex(t, name="ts")
    valid = ohlc_ok(d)
    dup = t.duplicated(False).to_numpy()
    meta = dict(
        rows=len(d),
        invalid=int((~valid).sum()),
        duplicates=int(dup.sum()),
        start=str(t.min()),
        end=str(t.max()),
        ordered=t.is_monotonic_increasing,
        extra_count=int(d.extra_unverified.notna().sum()),
        sha256=hashlib.sha256(raw).hexdigest(),
    )
    return d.drop(columns=["day", "time"]).loc[valid & ~dup].sort_index(), meta


def curves(archive, root):
    import pandas as pd

    check(archive, "spot.zip")
    results = []
    fs = {}
    with ZipFile(archive) as z:
        for yr in members(z):
            with nested(z, yr) as sub:
                for name in members(sub):
                    d, m = read_member(sub.read(name))
                    sym = Path(name).stem
                    if (
                        sym not in ("NIFTY", "NIFTY_F1")
                        or not (d.instrument == sym).all()
                    ):
                        raise ValueError("F1/spot identity")
                    good = d.between_time("09:16", "15:30")
                    g = good.groupby(good.index.normalize()).size()
                    good = good[good.index.normalize().isin(g[g == 375].index)]
                    results.append(
                        dict(
                            file=name,
                            **m,
                            usable_days=int((g == 375).sum()),
                            excluded_days=int(
                                d.index.normalize().nunique() - (g == 375).sum()
                            ),
                        )
                    )
                    fs.setdefault(sym, []).append(good)
    for k in fs:
        fs[k] = pd.concat(fs[k]).sort_index()
        if not fs[k].index.is_unique:
            raise ValueError("overlap")
        target = Path(root) / ARCHIVES["spot.zip"][2] / k
        target.mkdir(parents=True, exist_ok=True)
        fs[k].to_parquet(target / "bars.parquet", compression="zstd")
        dump(
            target / "snapshot.json",
            {
                "sha256": sha(target / "bars.parquet"),
                "label": "observed 09:16-15:30, semantics unverified",
            },
        )
    return fs, pd.DataFrame(results)


def option_month(z, month, key, ym, folder):
    import pandas as pd

    rows = []
    frames = []
    seen = set()

    def walk(inner, prefix):
        names = list(members(inner))
        for n in names:
            if n.lower().endswith(".zip"):
                if "CSV" in n.upper() and any("TXT" in x.upper() for x in names):
                    continue
                with nested(inner, n) as sub:
                    walk(sub, prefix + "/" + n)
            elif n.lower().endswith((".txt", ".csv")):
                row = dict(period=ym, file=prefix + "/" + n, status="QUARANTINE")
                try:
                    d, m = read_member(inner.read(n))
                    row.update(m)
                    side, k, exp = parse_option(Path(n).stem)
                    if d.empty or parse_option(d.instrument.iloc[0]) != (side, k, exp):
                        raise ValueError("instrument identity mismatch")
                    match = re.search(r"to\s+(\d\d-\d\d-\d\d)", prefix, re.I)
                    folder_exp = (
                        datetime.strptime(match[1], "%d-%m-%y").date().isoformat()
                        if match
                        else None
                    )
                    if exp and folder_exp and exp != folder_exp:
                        raise ValueError("conflicting expiration")
                    expiry = exp or folder_exp
                    if (side, k) in seen:
                        raise ValueError("duplicate contract")
                    if expiry and (
                        expiry[:7] != ym or str(d.index.max().date()) > expiry
                    ):
                        raise ValueError("expiration conflict")
                    d = d.between_time("09:15", "15:29")
                    if not len(d):
                        raise ValueError("no regular observations")
                    seen.add((side, k))
                    row.update(
                        right=side,
                        strike=k,
                        expiry=expiry,
                        identity="embedded"
                        if exp
                        else "folder"
                        if expiry
                        else "month_only",
                        status="UNAUTHENTICATED",
                        retained=len(d),
                        internal_gaps=int(
                            (
                                (d.index.to_series().diff() > pd.Timedelta(minutes=1))
                                & (
                                    d.index.normalize().to_series(index=d.index).diff()
                                    == pd.Timedelta(0)
                                )
                            ).sum()
                        ),
                    )
                    d["right"] = side
                    d["strike"] = k
                    d["expiry"] = expiry
                    frames.append(d)
                except (ValueError, IndexError, TypeError, UnicodeError) as e:
                    row["error"] = str(e)[:140]
                rows.append(row)
            else:
                rows.append(dict(period=ym, file=n, status="UNSUPPORTED"))

    with nested(z, month) as sub:
        walk(sub, key)
    if not frames:
        raise ValueError("no option rows " + ym)
    pd.concat(frames).to_parquet(folder / "bars.parquet", compression="zstd")
    dump(
        folder / "inventory.json",
        dict(period=ym, rows=rows, sha256=sha(folder / "bars.parquet")),
    )


def options(archive, root):
    import pandas as pd

    check(archive, "options.zip")
    items = []
    files = {}
    with ZipFile(archive) as z:
        for yr in members(z):
            year = int(re.search(r"20\d\d", yr)[0])
            with nested(z, yr) as a:
                for month in sorted(members(a)):
                    mi = list(calendar.month_name).index(Path(month).stem.split()[0])
                    ym = f"{year}-{mi:02d}"
                    folder = Path(root) / ARCHIVES["options.zip"][2] / "options3" / ym
                    folder.mkdir(exist_ok=True, parents=True)
                    if not (folder / "inventory.json").exists():
                        option_month(a, month, yr + "/" + month, ym, folder)
                    data = json.loads((folder / "inventory.json").read_text())
                    if (
                        data["sha256"] != sha(folder / "bars.parquet")
                        or data["period"] != ym
                    ):
                        raise ValueError("altered option snapshot")
                    items.extend(data["rows"])
                    files[ym] = folder / "bars.parquet"
                    print("Option month", ym, len(data["rows"]), flush=True)
    return pd.DataFrame(items), files


NSE_PINS = {
    "23DEC2020": (
        476889,
        "2e8045a2b28b0f4971bb54d173adcee4561b310b60c6106f311a5715ec6d872d",
    ),
    "23SEP2020": (
        446391,
        "1973df0c351c8023ac0750387d6c2573b6038eaaf6749cf563100ec31a0cf474",
    ),
    "24JUN2020": (
        516740,
        "0cd0cdb08baf1e86d7b5d780ff1b9a777b38debd7467ca8b399af62d59b4bb1c",
    ),
    "24SEP2020": (
        442170,
        "2ed304fdd51cdb556d806f0d2c76c93f855e8850a022209bd90b1edf9fe819f5",
    ),
    "25JUN2020": (
        503135,
        "520406c9ccc2407a7bb858aaf2e2cfd86053e949a374a3e305fe04fb375912f3",
    ),
    "31DEC2020": (
        481476,
        "d03c6d37343ed0fadeeafb136889cb8bbcebf43c58a90cda59aa61eddbb969ca",
    ),
}


def daily_reference(cache, online):
    import urllib.request

    import pandas as pd

    tables = []
    pins = []
    for day, (size, h) in NSE_PINS.items():
        url = (
            "https://archives.nseindia.com/content/historical/DERIVATIVES/2020/"
            + day[2:5]
            + "/fo"
            + day
            + "bhav.csv.zip"
        )
        path = Path(cache) / (day + ".zip")
        if not path.exists():
            if not online:
                raise FileNotFoundError("NSE daily ZIP missing " + day)
            with urllib.request.urlopen(url, timeout=30) as src:
                raw = src.read(size + 1)
            if len(raw) != size or hashlib.sha256(raw).hexdigest() != h:
                raise ValueError("unexpected NSE bytes")
            path.write_bytes(raw)
        if sha(path) != h:
            raise ValueError("altered NSE archive")
        d = pd.read_csv(path)
        d = d[
            d.SYMBOL.isin(["NIFTY", "BANKNIFTY"])
            & d.INSTRUMENT.isin(["FUTIDX", "OPTIDX"])
        ].copy()
        if not d.TIMESTAMP.eq(day[:2] + "-" + day[2:5] + "-" + day[5:]).all():
            raise ValueError("wrong trading date")
        d["expiry"] = pd.to_datetime(d.EXPIRY_DT, format="%d-%b-%Y").dt.strftime(
            "%Y-%m-%d"
        )
        d["day"] = datetime.strptime(day, "%d%b%Y").date().isoformat()
        if (d.expiry < d.day).any() or d.duplicated(
            ["SYMBOL", "INSTRUMENT", "expiry", "STRIKE_PR", "OPTION_TYP"]
        ).any():
            raise ValueError("invalid EOD identity")
        if (d.OPEN_INT < 0).any() or (d.CONTRACTS < 0).any():
            raise ValueError("negative OI or contracts")
        pins.append(
            dict(
                url=url,
                sha256=h,
                size=size,
                sample=day,
                source="NSE daily bhavcopy",
                rights="not cleared for redistribution",
            )
        )
        tables.append(d)
    return pd.concat(tables), pins


def reconcile(daily, fs, files):
    import pandas as pd

    rows = []
    for day, g in daily[daily.SYMBOL == "NIFTY"].groupby("day"):
        fut = g[g.INSTRUMENT == "FUTIDX"].sort_values("expiry").iloc[0]

        def match(contract, bars):
            if bars.empty:
                return
            rows.append(
                dict(
                    day=day,
                    kind=contract.INSTRUMENT,
                    expiry=contract.expiry,
                    right=contract.OPTION_TYP,
                    strike=contract.STRIKE_PR,
                    open_agrees=abs(bars.open.iloc[0] - contract.OPEN) < 0.0001,
                    high_agrees=abs(bars.high.max() - contract.HIGH) < 0.0001,
                    low_agrees=abs(bars.low.min() - contract.LOW) < 0.0001,
                    volume_matches_75=bars.volume.sum() == contract.CONTRACTS * 75,
                    oi_present=contract.OPEN_INT > 0,
                    minutes=len(bars),
                )
            )

        f = fs["NIFTY_F1"]
        match(fut, f[f.index.normalize() == pd.Timestamp(day, tz=TZ)])
        if day[:7] not in files:
            continue
        opt = pd.read_parquet(files[day[:7]])
        opt = opt[opt.index.normalize() == pd.Timestamp(day, tz=TZ)]
        for (k, r, expiry), bars in opt.groupby(["strike", "right", "expiry"]):
            x = g[(g.STRIKE_PR == k) & (g.OPTION_TYP == r) & (g.expiry == expiry)]
            if len(x) == 1:
                match(x.iloc[0], bars)
    return pd.DataFrame(rows)


def fee_schedule(day):
    from nexus_titan.cost.charges import IndianCostConfig

    if not "2020-07-01" <= day <= "2020-12-31":
        raise ValueError("no configured fee scenario outside 2020 H2")
    return IndianCostConfig(
        version="2020-H2-assumed",
        effective_date="2020-07-01",
        stt_futures_sell_pct=0.01,
        stt_options_sell_pct=0.05,
        exchange_turnover_futures_pct=0.002,
        exchange_turnover_options_pct=0.05,
        option_brokerage_flat=20,
    )


def size(lot, requested, prior_volume, price, capital, margin, limit=2):
    import numpy as np

    if (
        any(type(x) != int or x <= 0 for x in (lot, requested, limit))
        or not all(np.isfinite([price, capital, margin, prior_volume]))
        or min(price, capital, margin) <= 0
        or margin > 1
        or prior_volume < 0
    ):
        raise ValueError("invalid liquidity, price, lot or margin")
    return (
        min(
            requested,
            limit,
            int(prior_volume * 0.01 // lot),
            int(capital // (lot * price * margin)),
        )
        * lot
    )


def scenario(d, files, fs):
    """Single position per instrument/day. Fill size uses lagged volume only."""
    import numpy as np
    import pandas as pd

    from nexus_titan.cost.charges import calculate_indian_trade_costs

    days = d.loc["2020-07":"2020-12"].index.normalize().unique()
    rows = []
    probes = []
    for ym in sorted(set(days.strftime("%Y-%m"))):
        if ym not in files:
            continue
        opts = pd.read_parquet(files[ym])
        exp = opts.expiry.dropna().unique()
        if len(exp) != 1:
            continue
        expiry = exp[0]
        groups = {(k, r): x for (k, r), x in opts.groupby(["strike", "right"])}
        for day in days[days.strftime("%Y-%m") == ym]:
            key = day.strftime("%Y-%m-%d")
            if key >= expiry:
                continue

            def at(m):
                return day + pd.Timedelta(minutes=m)

            last = d.at[at(614), "close"]
            direction = 1 if last > d.at[at(584), "close"] else -1
            k = int(np.floor(last / 100 + 0.5) * 100)
            r = "CE" if direction == 1 else "PE"
            for kind, book, side, margin in [
                ("OPTIONS", groups.get((k, r)), 1, 1.0),
                ("F1_PROXY", fs["NIFTY_F1"], direction, 0.20),
            ]:
                details = dict(
                    day=key,
                    kind=kind,
                    expiry=expiry if kind == "OPTIONS" else None,
                    strike=k if kind == "OPTIONS" else None,
                    right=r if kind == "OPTIONS" else None,
                    side=side,
                    entry_label="10:17",
                    exit_label="11:17",
                )

                def reject(status):
                    probes.append(dict(**details, status=status))

                if (
                    book is None
                    or at(615) not in book.index
                    or at(617) not in book.index
                ):
                    reject("NO_ENTRY_DATA")
                    continue
                a = book.at[at(617), "open"]
                volume = book.at[at(615), "volume"]
                # Quantity decided before entry, then affordability checked at the actual open.
                q = size(75, 2, volume, book.at[at(615), "close"], 500000, margin)
                if not q or q * a * margin > 500000:
                    reject("NO_FILL")
                    continue
                if (
                    at(677) not in book.index
                    or at(675) not in book.index
                    or book.at[at(675), "volume"] < q
                ):
                    reject("UNRESOLVED_EXIT")
                    continue
                b = book.at[at(677), "open"]
                instrument = "OPTIONS" if kind == "OPTIONS" else "FUTURES"
                fees = [
                    calculate_indian_trade_costs(
                        action, float(price), q, instrument, fee_schedule(key)
                    )
                    for price, action in (
                        (a, "BUY" if side == 1 else "SELL"),
                        (b, "SELL" if side == 1 else "BUY"),
                    )
                ]
                costs = {
                    cat: sum(getattr(x, cat) for x in fees)
                    for cat in (
                        "brokerage",
                        "stt",
                        "exchange_charges",
                        "sebi_charges",
                        "stamp_duty",
                        "gst",
                    )
                }
                gross = (b - a) * q * side
                spread = (a + b) * q * (0.001 if kind == "OPTIONS" else 0.0001)
                slippage = (a + b) * q * (0.0005 if kind == "OPTIONS" else 0.0001)
                net = gross - sum(costs.values()) - spread - slippage
                rows.append(
                    dict(
                        **details,
                        **costs,
                        entry_open=a,
                        exit_open=b,
                        quantity=q,
                        partial=q < 150,
                        gross_inr=gross,
                        half_spread_cost=spread,
                        slippage=slippage,
                        net_inr=net,
                        stress_inr=net - spread - slippage,
                    )
                )
                probes.append(dict(**details, status="MODELED"))
    return pd.DataFrame(rows), pd.DataFrame(probes)
