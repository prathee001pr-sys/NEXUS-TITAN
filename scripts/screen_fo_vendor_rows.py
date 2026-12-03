"""Offline, bounded F&O vendor row inspection."""
import argparse
import io
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from screen_fo_vendor_sample import unique_pairs
from nexus_titan.data.fo_vendor_row_screen import inspect_vendor_rows, MAX_BYTES, MAX_ROWS
from nexus_titan.data.fo_vendor_sample_screen import VendorSampleBlocked
from nexus_titan.data.bounded_source import read_bounded_regular_file


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--role", choices=("futures","options"), required=True)
    p.add_argument("--csv", type=Path, required=True)
    p.add_argument("--mapping", type=Path, required=True)
    p.add_argument("--date", type=date.fromisoformat, required=True)
    p.add_argument("--byte-budget", type=int, default=MAX_BYTES)
    p.add_argument("--row-budget", type=int, default=MAX_ROWS)
    a = p.parse_args(argv)
    try:
        if any(p.is_symlink() for source in (a.mapping,a.csv) for p in (source,*source.parents)):
            raise VendorSampleBlocked("Linked private source blocked")
        if not 1<=a.byte_budget<=MAX_BYTES or not 1<=a.row_budget<=MAX_ROWS:
            raise VendorSampleBlocked("Invalid input budget")
        mapping=json.loads(read_bounded_regular_file(a.mapping,16384),object_pairs_hook=unique_pairs)
        raw=read_bounded_regular_file(a.csv,a.byte_budget)
        result=inspect_vendor_rows(io.BytesIO(raw),role=a.role,mapping=mapping,
            session_date=a.date,byte_budget=a.byte_budget,row_budget=a.row_budget)
    except (OSError, ValueError, RecursionError):
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False,
                          "broker_orders_transmitted":0}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
