"""Inspect both pinned sample partitions as one bounded batch."""
import argparse
from datetime import date
import json

from run_remote_history_audit import SAMPLES
from nexus_titan.data.remote_history_batch import audit_pinned_batch, MAX_BATCH_BYTES
from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", nargs="+", choices=tuple(SAMPLES), required=True)
    parser.add_argument("--date", type=date.fromisoformat)
    parser.add_argument("--byte-budget", type=int, default=MAX_BATCH_BYTES)
    parser.add_argument("--allow-network", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = audit_pinned_batch(
            tuple(SAMPLES[name] for name in args.samples),
            session_date=args.date, byte_budget=args.byte_budget,
            allow_network=args.allow_network,
        )
    except (RemoteHistoryBlocked, OSError):
        print(json.dumps({"status": "BLOCKED", "live_trading_authorized": False,
                          "broker_orders_transmitted": 0}))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
