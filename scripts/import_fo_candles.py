"""Convert offline Upstox-format expired 1minute JSON to the F&O bundle.
Require contracts.csv and calendar.csv plus YYYY-MM-DD_ID.json per session.
Each file is exactly one scheduled session. Verify instrument mapping and
volume units with your provider. No login, network, fills or interpolation.
"""

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.pack_fo_history import pack
from scripts.run_fo_walkforward import FIELDS, day, unique, read_bounded_regular_file


def convert(folder, output, *, source, volume_unit, capital, spread, slip):
    if volume_unit not in ("units", "lots"):
        raise ValueError("Declare the source volume unit")
    hashes = {}

    def read(name, limit):
        path = folder / name
        if path.is_symlink():
            raise ValueError("Unexpected link")
        raw = read_bounded_regular_file(path, limit)
        hashes[name] = hashlib.sha256(raw).hexdigest()
        return raw

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)

        def rows(name):
            raw = read(name, 32768)
            (root / name).write_bytes(raw)
            reader = csv.reader(io.StringIO(raw.decode("utf-8-sig")), strict=True)
            if next(reader, None) != FIELDS[name].split(","):
                raise ValueError("Header mismatch")
            return list(reader)

        master = rows("contracts.csv")
        plan = rows("calendar.csv")
        if not 6 <= len(plan) <= 64 or not 1 <= len(master) <= 64:
            raise ValueError("Invalid schedule size")
        lots = {}
        for row in master:
            if (
                len(row) != 7
                or row[0] in lots
                or not re.fullmatch("[A-Za-z0-9_-]{1,40}", row[0])
                or not re.fullmatch("[1-9][0-9]{0,4}", row[5])
            ):
                raise ValueError("Invalid instrument")
            lots[row[0]] = int(row[5])
        with (root / "minutes.csv").open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(FIELDS["minutes.csv"].split(","))
            for date, key in plan:
                day(date)
                if key not in lots:
                    raise ValueError("Unknown instrument")
                name = f"{date}_{key}.json"
                obj = json.loads(
                    read(name, 262144), object_pairs_hook=unique, parse_float=Decimal
                )
                if (
                    not isinstance(obj, dict)
                    or obj.get("status") != "success"
                    or not isinstance(obj.get("data"), dict)
                ):
                    raise ValueError("Provider response failed")
                candles = obj["data"].get("candles")
                if not isinstance(candles, list) or len(candles) != 375:
                    raise ValueError("Expected 375 complete minutes")
                for c in candles:
                    if (
                        not isinstance(c, list)
                        or len(c) != 7
                        or not isinstance(c[0], str)
                        or not c[0].startswith(date + "T")
                        or any(type(v) not in (int, Decimal) for v in c[1:5])
                        or any(type(v) != int or v < 0 for v in c[5:])
                    ):
                        raise ValueError("Invalid candle or open interest")
                if candles[0][0] > candles[-1][0]:
                    candles.reverse()
                for stamp, o, h, l, close, volume, _ in candles:
                    writer.writerow(
                        [
                            key,
                            stamp,
                            o,
                            h,
                            l,
                            close,
                            volume * (lots[key] if volume_unit == "lots" else 1),
                        ]
                    )
        result = pack(root, output, source, capital, spread, slip)
    return dict(
        result,
        inputs=hashes,
        volume_unit=volume_unit,
        open_interest_used=False,
        contract_identity_verified=False,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--source", choices=["operator_history", "synthetic"], required=True)
    p.add_argument("--volume-unit", choices=["units", "lots"], required=True)
    for k in ("capital", "spread", "slip"):
        p.add_argument("--" + k, required=True)
    print(json.dumps(convert(**vars(p.parse_args())), sort_keys=True))
