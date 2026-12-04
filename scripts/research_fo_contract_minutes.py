"""Score a hash-pinned private trade tape, option Parquet or schema-compatible CSV."""

from csv import Error as csv_error
import argparse
import json
from pathlib import Path
import sys
from zipfile import BadZipFile
import sqlite3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from nexus_titan.data.fo_pilot import SOURCES, DAILY_PINS, daily_comparison
from nexus_titan.research.fo_pilot import evaluate, persist_study


def fetch_sample(path, profile):
    _, url, pin = SOURCES[profile]
    return _fetch_pinned(path, url, pin)


def _fetch_pinned(path, url, pin):
    """Fetch only a fixed public sample. Reuse verified cache; publish atomically."""
    import hashlib
    import os
    from tempfile import NamedTemporaryFile
    from urllib.request import urlopen
    from nexus_titan.data.bounded_source import read_bounded_regular_file

    if path.exists() or path.is_symlink():
        if (
            hashlib.sha256(read_bounded_regular_file(path, 64_000_000)).hexdigest()
            != pin
        ):
            raise ValueError("Existing private file differs from source pin")
        return
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temporary = Path(tmp.name)
    try:
        h = hashlib.sha256()
        with urlopen(url, timeout=30) as response, temporary.open("wb") as target:
            if not response.geturl().startswith("https://"):
                raise ValueError("HTTPS source required")
            while block := response.read(65536):
                if target.tell() + len(block) > 64_000_000:
                    raise ValueError("source exceeds budget")
                h.update(block)
                target.write(block)
            target.flush()
            os.fsync(target.fileno())
        if h.hexdigest() != pin:
            raise ValueError("Published sample differs from pinned version")
        try:
            os.link(temporary, path)
        except FileExistsError:
            if (
                hashlib.sha256(read_bounded_regular_file(path, 64_000_000)).hexdigest()
                != pin
            ):
                raise ValueError("Concurrent cache mismatch")
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", required=True, choices=SOURCES)
    p.add_argument("--input", type=Path, required=True)
    p.add_argument(
        "--fetch",
        action="store_true",
        help="download or reuse the exact published sample",
    )
    p.add_argument(
        "--csv-sha256", help="use a private CSV with the documented minute-bar schema"
    )
    p.add_argument(
        "--memory",
        type=Path,
        help="checkpoint this evaluation in private TITAN EVOLVE SQLite",
    )
    p.add_argument(
        "--daily-dir",
        type=Path,
        help="also compare the eight pinned NSE daily archives for this option partition",
    )
    p.add_argument("--spread-stress", action="store_true",
                   help="rerun identical windows at hypothetical 10 and 50 bps full spread")
    p.add_argument("--serial-capital", action="store_true",
                   help="rerun nonoverlapping option windows with one carried model cash account")
    p.add_argument("--volume-stress", action="store_true",
                   help="hypothetical entry cap at 1% and 5% of previous completed raw bar volume")
    p.add_argument("--excursions", action="store_true", help="report lower-bound long-option model MAE/MFE")
    args = p.parse_args(argv)
    try:
        if args.daily_dir and (args.csv_sha256 or args.profile == "nse-trades"):
            raise ValueError("Daily comparison requires a published Parquet partition")
        if args.fetch:
            if args.csv_sha256:
                raise ValueError("CSV input is local only")
            fetch_sample(args.input, args.profile)
        report = evaluate(args.input, args.profile, csv_sha256=args.csv_sha256,
                          spread_stress=args.spread_stress, serial_capital=args.serial_capital,
                          volume_stress=args.volume_stress, excursion_review=args.excursions)
        if args.daily_dir:
            if args.fetch:
                for name, pin in DAILY_PINS.items():
                    _fetch_pinned(
                        args.daily_dir / name,
                        "https://archives.nseindia.com/content/historical/DERIVATIVES/2023/JAN/"
                        + name,
                        pin,
                    )
            report["daily_comparison"] = daily_comparison(
                args.input, args.profile, args.daily_dir
            )
        if args.memory:
            from nexus_titan.self_improvement.engine import LearningStore

            report["new_memory_records"] = persist_study(
                report, LearningStore(args.memory)
            )
    except ImportError:
        print(
            json.dumps(
                {
                    "status": "BLOCKED",
                    "reason": "Parquet requires pyarrow in the runner interpreter",
                }
            )
        )
        return 2
    except (OSError, ValueError, sqlite3.Error, BadZipFile, csv_error) as exc:
        print(json.dumps({"status": "BLOCKED", "failure_type": type(exc).__name__}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0 if report["status"] == "SCORED" else 3


if __name__ == "__main__":
    raise SystemExit(main())
