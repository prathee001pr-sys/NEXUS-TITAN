"""Strict, start-labelled spot intake. Missing candles are never synthesized."""

import hashlib
import json
import os
import tempfile
import urllib.request
import zipfile
from pathlib import Path

TZ = "Asia/Kolkata"
NAMES = {
    "NIFTY": "NIFTY 50_minute.csv",
    "BANKNIFTY": "NIFTY BANK_minute.csv",
    "VIX": "INDIA VIX_minute.csv",
}
PINS = {
    "NIFTY": "359a3ad605f9d47ae565270b4bbe89e140bba5244c2e17650c92f64663053429",
    "BANKNIFTY": "2d66b121b0585d8daaed532943c7e68a2c2d9c1f6ec615c4da07fb116fe0fadd",
    "VIX": "bcf7345108926c09434776ff6b5aa1ff7e27d37cc1993e037bb5222bb9497030",
}
ARCHIVES = {
    "spot.zip": (
        "https://zenodo.org/records/10899828/files/Nifty%20spot%20and%20futures%20data.zip?download=1",
        9033000,
        "056e7331c1fda5625167fbb38aed31f7fbc22cb864c31bf8c41c887700e9023e",
        "240aecc77a7275ec2f05a092b976bf91",
    ),
    "options.zip": (
        "https://zenodo.org/records/10899828/files/Nifty%20Options%20Data.zip?download=1",
        311874449,
        "5d2e79dc4a3a58f5091c0950221a370f0ec68117295e0c95bb0986d66e032722",
        "717d15361af52d1d654b4909d998967e",
    ),
    "kaggle.zip": (
        "https://www.kaggle.com/api/v1/datasets/download/debashis74017/nifty-50-minute-data?datasetVersionNumber=18",
        874033380,
        "9f2bd2fc4ec1e9e75adcd51be453bdd2638561e6bca403c199857836631c4bef",
        "f02a9986acea2e6f2f3a1ad5839815fd",
    ),
}


def sha(p, algo="sha256"):
    with Path(p).open("rb") as f:
        return hashlib.file_digest(f, algo).hexdigest()


def dump(p, v):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    s = json.dumps(
        v, sort_keys=True, ensure_ascii=True, allow_nan=False, indent=2, default=str
    )
    with tempfile.NamedTemporaryFile("w", dir=p.parent, delete=False) as f:
        f.write(s + "\n")
    os.replace(f.name, p)


def check(p, name):
    _, size, h, m = ARCHIVES[name]
    if p.stat().st_size != size or sha(p) != h or sha(p, "md5") != m:
        raise ValueError("archive integrity error " + name)
    return p


def acquire(root, name, online=False):
    root = Path(root)
    root.mkdir(exist_ok=True, parents=True)
    p = root / name
    url, size, h, m = ARCHIVES[name]
    if p.is_file():
        return check(p, name)
    if not online:
        raise FileNotFoundError(name + " missing and networking disabled")
    temp = p.with_suffix(".partial")
    with urllib.request.urlopen(url, timeout=90) as stream, temp.open("wb") as f:
        if not stream.geturl().startswith("https://"):
            raise ValueError("non-HTTPS redirect")
        while chunk := stream.read(1024 * 1024):
            if f.tell() + len(chunk) > size:
                raise ValueError("oversized archive")
            f.write(chunk)
    check(temp, name)
    os.replace(temp, p)
    return p


def discover(root, cache, online=False):
    found = {}
    for s, n in NAMES.items():
        files = [x for x in Path(root).rglob(n) if x.is_file() and not x.is_symlink()]
        if len(files) > 1:
            raise ValueError("ambiguous input: " + n)
        if files:
            found[s] = files[0]
    if found.keys() == NAMES.keys():
        return found
    if found:
        raise ValueError(
            "incomplete attached set, missing " + str(NAMES.keys() - found.keys())
        )
    archive = acquire(cache, "kaggle.zip", online)
    with zipfile.ZipFile(archive) as z:
        for s, n in NAMES.items():
            p = Path(cache) / n
            if not p.exists() or sha(p) != PINS[s]:
                p.write_bytes(z.read(n))
            found[s] = p
    return found


def ohlc_ok(d):
    import numpy as np

    x = d[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
    o, h, l, c, v = x.T
    return (
        np.isfinite(x).all(axis=1)
        & (l > 0)
        & (l <= np.minimum(o, c))
        & (np.maximum(o, c) <= h)
        & (v >= 0)
        & (v == np.floor(v))
    )


def validate(d, calendar=None):
    import pandas as pd

    d = d.copy()
    if set(d) != set(["date", "open", "high", "low", "close", "volume"]):
        raise ValueError("date and exact OHLCV schema required")
    t = pd.to_datetime(d.pop("date"), errors="raise")
    if t.isna().any():
        raise ValueError("null timestamp")
    t = t.dt.tz_localize(TZ) if t.dt.tz is None else t.dt.tz_convert(TZ)
    d = d.apply(pd.to_numeric, errors="raise")
    d.index = pd.DatetimeIndex(t, name="ts")
    dup = d.index.duplicated(False)
    conflicting = d[dup].reset_index().drop_duplicates().ts.duplicated(False)
    valid = ohlc_ok(d)
    mins = t.dt.hour * 60 + t.dt.minute
    profile = (mins.between(555, 929) & (t == t.dt.floor("min"))).to_numpy()
    day = d.index.normalize()
    flags = (
        pd.DataFrame(
            dict(
                rows=1,
                invalid=~valid,
                off_grid=~profile,
                duplicates=dup,
                valid=profile & valid & ~dup,
            ),
            index=day,
        )
        .groupby(level=0)
        .sum()
    )
    flags["missing_or_invalid"] = 375 - flags.valid
    flags["eligible"] = (flags.valid == 375) & (flags.rows == 375)
    if calendar is not None:
        expected = pd.DatetimeIndex(
            pd.to_datetime(calendar, errors="raise")
        ).tz_localize(TZ)
        if (
            expected.empty
            or expected.has_duplicates
            or not expected.equals(expected.normalize())
        ):
            raise ValueError("invalid calendar")
        flags = flags.reindex(flags.index.union(expected), fill_value=0)
        flags["in_calendar"] = flags.index.isin(expected)
        flags["eligible"] = (
            (flags.valid == 375) & (flags.rows == 375) & flags.in_calendar
        )
        flags["missing_or_invalid"] = 375 - flags.valid
    out = d[day.isin(flags.index[flags.eligible])].sort_index()
    if len(out) != int(flags.eligible.sum()) * 375 or not out.index.is_unique:
        raise ValueError("incomplete grid")
    return (
        out,
        flags,
        dict(
            raw=len(t),
            off_grid=int((~profile).sum()),
            invalid=int((~valid).sum()),
            duplicate_rows=int(dup.sum()),
            conflict_rows=int(conflicting.sum()),
            source_ordered=bool(t.is_monotonic_increasing),
            sessions=int(flags.eligible.sum()),
            candles=len(out),
            start=str(out.index.min()),
            end=str(out.index.max()),
            calendar="user supplied standard days"
            if calendar is not None
            else "observed exact grid only",
            calendar_authenticated=False,
            volume_all_zero=bool((out.volume == 0).all()),
        ),
    )


def bars(d, n):
    import numpy as np

    if n not in (1, 5, 15, 30, 60, 375):
        raise ValueError("invalid interval")
    if n == 1:
        return d
    group = np.arange(len(d)) // 375 * 375 + (np.arange(len(d)) % 375 // n) * n
    z = d.groupby(group).agg(
        dict(open="first", high="max", low="min", close="last", volume="sum")
    )
    z["minutes"] = np.bincount(group)[z.index]
    z.index = d.index.take(z.index)
    return z


def snapshot(path, symbol, root, calendar=None, allow_changed=False):
    import pandas as pd

    digest = sha(path)
    if symbol in PINS and digest != PINS[symbol] and not allow_changed:
        raise ValueError(
            symbol + " source changed; review first, then --allow-new-snapshot"
        )
    dest = (
        Path(root)
        / "spot"
        / symbol
        / digest
        / (sha(calendar) if calendar else "observed")
        / "grid3"
    )
    index = dest / "manifest.json"
    if index.exists():
        doc = json.loads(index.read_text())
        if doc["sha256"] != digest or not all(
            sha(dest / n) == h for n, h in doc["files"].items()
        ):
            raise ValueError("altered snapshot " + symbol)
        return pd.read_parquet(dest / "1.parquet"), doc, dest
    dest.mkdir(parents=True, exist_ok=True)
    d, flags, m = validate(
        pd.read_csv(path), pd.read_csv(calendar)["date"] if calendar else None
    )
    if d.empty or sha(path) != digest:
        raise ValueError("empty or changed source " + symbol)
    flags.to_csv(dest / "sessions.csv")
    for n in (1, 5, 15, 30, 60, 375):
        bars(d, n).to_parquet(dest / f"{n}.parquet", compression="zstd")
    m.update(
        sha256=digest,
        symbol=symbol,
        kind="SPOT_INDEX",
        timezone=TZ,
        source="debashis74017/nifty-50-minute-data v18"
        if digest == PINS.get(symbol)
        else "owner input, unverified",
        rights="CC0 metadata, contributor disclaims ownership, private research only"
        if digest == PINS.get(symbol)
        else "unknown",
        redistribution=False,
        exchange_authenticated=False,
        files={
            x.name: sha(x) for x in dest.iterdir() if x.suffix in (".parquet", ".csv")
        },
    )
    dump(index, m)
    return d, m, dest


def matrix(d):
    import numpy as np

    if len(d) % 375 or not d.index.is_monotonic_increasing or not d.index.is_unique:
        raise ValueError("session alignment")
    dates = d.index[::375].normalize()
    if not np.array_equal(
        d.index.asi8,
        (dates.asi8[:, None] + np.arange(555, 930) * 60_000_000_000).ravel(),
    ):
        raise ValueError("invalid minute sequence")
    return dict(day=dates, **{c: d[c].to_numpy(float).reshape(-1, 375) for c in d})
