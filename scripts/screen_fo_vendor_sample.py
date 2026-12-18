"""Screen a private CSV header using an explicit local mapping; no network."""
import argparse
import io
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nexus_titan.data.fo_vendor_sample_screen import inspect_vendor_header, VendorSampleBlocked
from nexus_titan.data.bounded_source import read_bounded_regular_file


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
        if any(p.is_symlink() for source in (a.mapping,a.csv) for p in (source,*source.parents)):
            raise VendorSampleBlocked("Linked private source blocked")
        mapping = json.loads(read_bounded_regular_file(a.mapping,16384),object_pairs_hook=unique_pairs)
        raw=read_bounded_regular_file(a.csv,8*1024*1024)
        result=inspect_vendor_header(io.BytesIO(raw),role=a.role,mapping=mapping)
    except (OSError, ValueError, RecursionError):
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False,
                          "broker_orders_transmitted":0}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"]=="HEADER_COVERAGE_ONLY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
