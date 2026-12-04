"""Private adapters for the published samples. No downloader or order capability."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import hashlib
import io
from pathlib import Path
import re
from zipfile import ZipFile

from nexus_titan.data.bounded_source import read_bounded_regular_file
from nexus_titan.data.ohlcv import OHLCVCandle

IST = timezone(timedelta(hours=5, minutes=30))
NSE_DAY = date(2024, 12, 30)
JAN_DAYS = tuple(date(2023, 1, d) for d in (16, 17, 18, 19, 20, 23, 24, 25))
NSE_MEMBER = "Download Sample Files for F&O/Trades/30122024 trades.txt"
HF_REV = "0f4800e43e6f96cec0794369d78eb4d3c4211ef5"
SOURCES = {
    "nse-trades": (
        "official-trades.zip",
        "https://archives.nseindia.com/web/sites/default/files/inline-files/Download%20Sample%20Files%20for%20F%26O.zip",
        "c883387f2b4d148a278d5e8b949d3006647ee0c2b278ebfa0cdd7d8a0b6f59bb",
    ),
}
for market, pin in (
    ("NIFTY", "78aa885290e9db3f3cdf3fbd6fda8e2bb0df42ae533f9413ceda2410129c61c2"),
    ("BANKNIFTY", "dae5f4c8d1a69054a471c7f4e086c8989f25196e276cb41371d3891d0f73de32"),
):
    SOURCES[market] = (
        market + ".parquet",
        f"https://huggingface.co/datasets/thetrademarkk/india-index-options-1m/resolve/{HF_REV}/options/{market}/2023-01-25.parquet",
        pin,
    )

COLUMNS = (
    "timestamp",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "open_interest",
    "trading_day",
    "symbol",
    "strike",
    "option_type",
    "expiry",
)


@dataclass(frozen=True, order=True)
class Contract:
    market: str
    expiry: date
    side: str
    strike: int

    @property
    def name(self):
        return f"{self.market}.{self.expiry}.{self.side}.{self.strike}"


def contracts(source):
    if source == "nse-trades":
        return tuple(
            Contract(m, e, side, strike)
            for m, fut, opt, k in (
                ("NIFTY", date(2025, 1, 30), date(2025, 1, 2), 24000),
                ("BANKNIFTY", date(2025, 1, 29), date(2025, 1, 29), 52000),
            )
            for side, e, strike in (("FUT", fut, 0), ("CE", opt, k), ("PE", opt, k))
        )
    if source not in ("NIFTY", "BANKNIFTY"):
        raise ValueError("unknown source profile")
    return tuple(
        Contract(source, date(2023, 1, 25), side, 18000 if source == "NIFTY" else 42000)
        for side in ("CE", "PE")
    )


def _number(value, *, positive=False, whole=False):
    if isinstance(value, bool) or not re.fullmatch(
        r"[0-9]{1,13}(?:\.[0-9]{1,8})?", str(value)
    ):
        raise ValueError("invalid market number")
    n = Decimal(str(value))
    if (positive and not n) or (whole and n != int(n)) or n > 10**12:
        raise ValueError("market number outside bounds")
    return n


def _nse_minutes(raw, selected, stats):
    # The sample is unordered and trade numbers can repeat across instruments.
    # Resolve OHLC by exchange second. Within-second time priority is unknown.
    wanted = {
        (
            c.market,
            c.expiry.strftime("%Y%m%d"),
            "FF" if c.side == "FUT" else c.side,
            Decimal(c.strike),
        ): c
        for c in selected
    }
    groups = defaultdict(list)
    seen = set()
    with ZipFile(io.BytesIO(raw)) as archive:
        members = [m for m in archive.infolist() if m.filename == NSE_MEMBER]
        if len(members) != 1 or members[0].file_size > 48_000_000:
            raise ValueError("invalid trade member")
        with archive.open(members[0]) as f:
            for line in f:
                stats["source_rows"] += 1
                if len(line) > 512 or stats["source_rows"] > 600_000:
                    raise ValueError("trade input exceeds pilot budget")
                number, market, kind, expiry, side, level, strike, when, price, qty = (
                    line.decode("ascii").strip().split("|")
                )
                if (
                    market not in ("NIFTY", "BANKNIFTY")
                    or kind not in ("OPTIDX", "FUTIDX")
                    or level != "0"
                ):
                    continue
                contract = wanted.get((market, expiry, side, _number(strike)))
                if not contract:
                    continue
                if kind != ("FUTIDX" if side == "FF" else "OPTIDX") or not re.fullmatch(
                    r"[0-9]{1,15}", number
                ):
                    raise ValueError("invalid trade identity")
                identity = (contract, number)
                if identity in seen or len(seen) >= 100_000:
                    raise ValueError("duplicate trade or selection over budget")
                seen.add(identity)
                clock = time.fromisoformat(when)
                if not re.fullmatch(r"\d\d:\d\d:\d\d", when) or not time(
                    9, 15
                ) <= clock < time(15, 30):
                    raise ValueError("unexpected trade time")
                minute = datetime.combine(NSE_DAY, clock.replace(second=0), IST)
                groups[contract, minute].append(
                    (
                        clock.second,
                        _number(price, positive=True),
                        _number(qty, positive=True, whole=True),
                    )
                )
    stats["selected_rows"] = len(seen)
    output = {}
    for (contract, minute), trades in groups.items():
        first = min(t[0] for t in trades)
        last = max(t[0] for t in trades)
        opens = {p for t, p, _ in trades if t == first}
        closes = {p for t, p, _ in trades if t == last}
        if len(opens) != 1 or len(closes) != 1:
            stats["ambiguous_minutes_excluded"] += 1
            continue
        prices = [p for _, p, _ in trades]
        output[contract, minute] = (
            OHLCVCandle(
                contract.name,
                "1m",
                minute,
                opens.pop(),
                max(prices),
                min(prices),
                closes.pop(),
                sum(q for _, _, q in trades),
                "sample trades",
            ),
            None,
        )
    return output


def _bar_rows(raw, fmt):
    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
        if len(reader.fieldnames or []) != len(COLUMNS) or set(
            reader.fieldnames
        ) != set(COLUMNS):
            raise ValueError("CSV schema mismatch")
        yield from reader
        return
    import pyarrow.parquet as pq

    table = pq.ParquetFile(
        io.BytesIO(raw),
        thrift_string_size_limit=1_000_000,
        thrift_container_size_limit=100_000,
    )
    meta = table.metadata
    if (
        meta.num_rows > 700_000
        or meta.num_row_groups > 1000
        or meta.num_columns != len(COLUMNS)
        or set(table.schema_arrow.names) != set(COLUMNS)
        or sum(meta.row_group(i).total_byte_size for i in range(meta.num_row_groups))
        > 180_000_000
    ):
        raise ValueError("Parquet schema or size outside pilot budget")
    for batch in table.iter_batches(batch_size=4096, use_threads=False):
        yield from batch.to_pylist()


def _vendor_minutes(raw, fmt, selected, stats, *, end_label=False):
    wanted = {
        (c.market, c.expiry.isoformat(), str(c.strike), c.side): c for c in selected
    }
    expected_days = {d.isoformat() for d in JAN_DAYS}
    output = {}
    for row in _bar_rows(raw, fmt):
        stats["source_rows"] += 1
        if stats["source_rows"] > 700_000 or None in row or None in row.values():
            raise ValueError("unsupported row")
        contract = wanted.get(
            (row["symbol"], row["expiry"], str(row["strike"]), row["option_type"])
        )
        if not contract or row["trading_day"] not in expected_days:
            continue
        stamp = datetime.fromisoformat(str(row["timestamp"]))
        if stamp.utcoffset() is None:
            raise ValueError("ambiguous timezone")
        stamp = stamp.astimezone(IST)
        if (
            stamp.date().isoformat() != row["trading_day"]
            or stamp.second
            or stamp.microsecond
            or stamp.date() > contract.expiry
        ):
            raise ValueError("invalid minute identity")
        stats["selected_rows"] += 1
        if not (
            time(9, 15) <= stamp.time() < time(15, 30)
            or (end_label and stamp.time() == time(15, 30))
        ):
            stats["outside_regular_window_rows"] += 1
            continue
        values = [
            _number(row[k], positive=True) for k in ("open", "high", "low", "close")
        ]
        bar = OHLCVCandle(
            contract.name,
            "1m",
            stamp,
            *values,
            _number(row["volume"], whole=True),
            "vendor bar",
        )
        value = (bar, _number(row["open_interest"], whole=True))
        key = (contract, stamp)
        if key in output:
            if output[key] != value:
                raise ValueError("conflicting source bars")
            stats["identical_rows_collapsed"] += 1
        else:
            output[key] = value
    return output


def read_pilot(path: Path, profile, *, csv_sha256=None):
    selected = contracts(profile)
    pin = SOURCES[profile][2] if csv_sha256 is None else csv_sha256
    if not re.fullmatch(r"[0-9a-f]{64}", pin) or (
        csv_sha256 and profile == "nse-trades"
    ):
        raise ValueError("invalid source pin")
    raw = read_bounded_regular_file(path, 64_000_000)
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError("source pin mismatch")
    stats = Counter()
    if profile == "nse-trades":
        bars = _nse_minutes(raw, selected, stats)
    else:
        bars = _vendor_minutes(raw, "csv" if csv_sha256 else "parquet", selected, stats)
    return selected, bars, dict(stats), pin


DAILY_PINS = {
    "fo16JAN2023bhav.csv.zip": "7f0b2103dcafccc4d3878337658ff9b8a970e71a66f2b3559b2de4e8ef638dc1",
    "fo17JAN2023bhav.csv.zip": "3c005f576d58da652ffb7b5310b6fc03250290c3b3b1a50b1ae2dfd3cf3314c4",
    "fo18JAN2023bhav.csv.zip": "ddaa7bacf725d5fe241f330ba80a78a068c1c75127d0bd1d3cb2f177963574fb",
    "fo19JAN2023bhav.csv.zip": "a382dbaa4d4cce5ae8f1daf6ccd863fbabf329bbe5e5f096543e18bf79e6f94d",
    "fo20JAN2023bhav.csv.zip": "48590bf91f79157a999bf70b6d72b01af7b8b24028d5f4f56ed27688d10625a8",
    "fo23JAN2023bhav.csv.zip": "e7aae0f04e49e00512c867503550d5a6ef488106282669f72aaec856aa6d9c8d",
    "fo24JAN2023bhav.csv.zip": "4601f1cc33759c7ce9cc210f0fb0137a7581b36c5066a74da29aae23c40a4ba9",
    "fo25JAN2023bhav.csv.zip": "d805164e518d3cea64b80def69f4f3dc8c2d8062db230a0838a02a3dd08f6075",
}


def _quantity_diagnostics(observations, record, lot):
    """Show competing quantity conventions; never select the closest one as truth."""
    if type(lot) is not int or lot <= 0 or not observations:
        raise ValueError("positive assumed lot and observations required")
    exchange_contracts = int(_number(record["CONTRACTS"], whole=True))
    exchange_oi = int(_number(record["OPEN_INT"], whole=True))
    regular = [row for row in observations if row[0].time() < time(15, 30)]
    variants = {}
    for label, rows in (("regular_labels", regular), ("including_1530_label", observations)):
        if not rows:
            variants[label] = None
            continue
        volume = sum(int(row[1].volume) for row in rows)
        oi = int(rows[-1][2])
        volume_delta = {
            "vendor_as_units": volume - exchange_contracts * lot,
            "vendor_as_contracts": volume * lot - exchange_contracts * lot,
        }
        oi_delta = {
            "vendor_as_exchange_units": oi - exchange_oi,
            "vendor_as_contracts_exchange_as_units": oi * lot - exchange_oi,
            "vendor_as_units_exchange_as_contracts": oi - exchange_oi * lot,
        }
        variants[label] = {
            "observed_labels": len(rows),
            "last_label": rows[-1][0].isoformat(),
            "vendor_volume_raw": volume,
            "vendor_last_oi_raw": oi,
            "volume_delta_in_assumed_units": volume_delta,
            "oi_delta_under_alternative_conventions": oi_delta,
            "exact_volume_matches": [k for k, v in volume_delta.items() if v == 0],
            "exact_oi_matches": [k for k, v in oi_delta.items() if v == 0],
        }
    return {
        "assumed_lot_size": lot,
        "exchange_contracts_raw": exchange_contracts,
        "exchange_open_interest_raw": exchange_oi,
        "has_1530_label": any(row[0].time() == time(15, 30) for row in observations),
        "variants": variants,
        "quantity_convention_verified": False,
        "liquidity_evidence_verified": False,
    }


def daily_comparison(path, profile, folder):
    """Compare vendor extrema, quantity and final OI against separately pinned daily reports."""
    if profile not in ("NIFTY", "BANKNIFTY"):
        raise ValueError("Option partition required")
    raw = read_bounded_regular_file(path, 64_000_000)
    if hashlib.sha256(raw).hexdigest() != SOURCES[profile][2]:
        raise ValueError("Option source digest mismatch")
    selected = contracts(profile)
    bars = _vendor_minutes(raw, "parquet", selected, Counter(), end_label=True)
    rows = []
    lot = 50 if profile == "NIFTY" else 25
    for day in JAN_DAYS:
        label = f"fo{day.day:02d}JAN2023bhav.csv"
        archive = label + ".zip"
        data = read_bounded_regular_file(folder / archive, 4_000_000)
        pin = hashlib.sha256(data).hexdigest()
        if pin != DAILY_PINS[archive]:
            raise ValueError("Daily reference pin mismatch")
        with ZipFile(io.BytesIO(data)) as z:
            if z.namelist() != [label] or z.getinfo(label).file_size > 12_000_000:
                raise ValueError("Unexpected daily member")
            with z.open(label) as f:
                targets = [
                    r
                    for r in csv.DictReader(io.TextIOWrapper(f, encoding="ascii"))
                    if r["SYMBOL"] == profile
                    and r["INSTRUMENT"] == "OPTIDX"
                    and r["EXPIRY_DT"].upper() == "25-JAN-2023"
                    and Decimal(r["STRIKE_PR"]) == selected[0].strike
                ]
        for c in selected:
            daily = [
                r
                for r in targets
                if r["OPTION_TYP"] == c.side
                and r["TIMESTAMP"].upper() == f"{day.day:02d}-JAN-2023"
            ]
            observations = sorted(
                (t, b, oi)
                for (contract, t), (b, oi) in bars.items()
                if contract == c and t.date() == day
            )
            if len(daily) != 1 or not observations:
                raise ValueError("Missing or ambiguous reference comparison")
            record = daily[0]
            rows.append(
                dict(
                    contract=c.name,
                    day=day.isoformat(),
                    daily_sha256=pin,
                    quantity_diagnostics=_quantity_diagnostics(observations, record, lot),
                    range_matches=(
                        max(b.high for _, b, _ in observations)
                        == Decimal(record["HIGH"])
                        and min(b.low for _, b, _ in observations)
                        == Decimal(record["LOW"])
                    ),
                    volume_delta_vendor_minus_exchange_units=int(
                        sum(b.volume for _, b, _ in observations)
                    )
                    - int(record["CONTRACTS"]) * lot,
                    oi_delta_vendor_last_minus_exchange=int(observations[-1][2])
                    - int(record["OPEN_INT"]),
                )
            )
    return dict(
        rows=rows,
        daily_range_matches=sum(r["range_matches"] for r in rows),
        volume_matches=sum(
            r["volume_delta_vendor_minus_exchange_units"] == 0 for r in rows
        ),
        final_oi_matches=sum(
            r["oi_delta_vendor_last_minus_exchange"] == 0 for r in rows
        ),
        quantity_convention_verified=False,
        liquidity_evidence_verified=False,
        minute_path_verified=False,
        same_close_definition_verified=False,
    )
