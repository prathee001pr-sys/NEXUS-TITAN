"""Evaluate fixed candidate rules on pinned prior-session futures labels."""
import argparse
import json
from pathlib import Path

from describe_remote_history_month import PAIRS
from run_remote_history_audit import SAMPLES
from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked
from nexus_titan.research.remote_history_walkforward import fetch_and_walkforward_month, walkforward_month


def _read(path, spec):
    with path.open("rb") as stream:
        return stream.read(spec.byte_count + 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", choices=tuple(k for k in PAIRS if k.endswith("-futures")), required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--allow-network", action="store_true")
    mode.add_argument("--local-files", nargs=2, type=Path, metavar=("NIFTY", "BANKNIFTY"))
    args = parser.parse_args(argv)
    month, left, right = PAIRS[args.pair]
    specs = (SAMPLES[left], SAMPLES[right])
    try:
        if args.allow_network:
            report = fetch_and_walkforward_month(specs, month=month, allow_network=True)
        else:
            report = walkforward_month(tuple((s, _read(p, s)) for s, p in zip(specs, args.local_files)), month=month)
    except (RemoteHistoryBlocked, OSError):
        print(json.dumps({"status": "BLOCKED", "paper_order_authorized": False,
                          "live_trading_authorized": False, "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0 if report["evaluated_days"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
