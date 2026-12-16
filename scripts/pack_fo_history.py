"""Build a local research bundle from contracts.csv, calendar.csv and minutes.csv.
Supply explicit assumptions. See run_fo_walkforward.FIELDS. Never upload source
files to a public repository. A digest pins bytes, not exchange provenance.
"""

import argparse
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.run_fo_walkforward import FIELDS, prepare, read_bounded_regular_file


def pack(folder, output, source, capital, spread, slip):
    parts = {}
    for name in FIELDS:
        path = folder / name
        if path.is_symlink():
            raise ValueError("Input links are not supported")
        parts[name] = read_bounded_regular_file(
            path, 4194304 if name == "minutes.csv" else 32768
        )
    manifest = dict(
        source=source,
        capital=capital,
        spread_bps=spread,
        slippage_per_side=slip,
        timezone="Asia/Kolkata",
        timestamp_label="start",
        volume_unit="units",
        sha256={k: hashlib.sha256(v).hexdigest() for k, v in parts.items()},
    )
    parts["manifest.json"] = json.dumps(manifest, sort_keys=True).encode()
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        for name, data in sorted(parts.items()):
            z.writestr(zipfile.ZipInfo(name), data)
    raw = stream.getvalue()
    _, days = prepare(raw)
    with output.open("xb") as f:
        f.write(raw)
    return dict(
        sha256=hashlib.sha256(raw).hexdigest(),
        sessions=len(days),
        source=source,
        verified_market_data=False,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--source", choices=["operator_history", "synthetic"], required=True)
    for key in ("capital", "spread-bps", "slippage-per-side"):
        p.add_argument("--" + key, required=True)
    args = p.parse_args()
    print(
        json.dumps(
            pack(
                args.folder,
                args.output,
                args.source,
                args.capital,
                args.spread_bps,
                args.slippage_per_side,
            )
        )
    )
