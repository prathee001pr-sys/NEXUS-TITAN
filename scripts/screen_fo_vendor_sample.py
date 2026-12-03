"""Screen a private CSV header using an explicit local mapping; no network."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nexus_titan.data.fo_vendor_sample_screen import inspect_vendor_header, VendorSampleBlocked


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise VendorSampleBlocked("Duplicate mapping key")
        result[key] = value
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--role", choices=("futures","options"), required=True)
    p.add_argument("--csv", type=Path, required=True)
    p.add_argument("--mapping", type=Path, required=True)
    a = p.parse_args(argv)
    try:
        with a.mapping.open("rb") as f:
            raw = f.read(16385)
        if len(raw)>16384:
            raise VendorSampleBlocked("Oversized mapping")
        mapping = json.loads(raw, object_pairs_hook=unique_pairs)
        with a.csv.open("rb") as f:
            result = inspect_vendor_header(f, role=a.role, mapping=mapping)
    except (OSError, ValueError, RecursionError):
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False,
                          "broker_orders_transmitted":0}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"]=="HEADER_COVERAGE_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
