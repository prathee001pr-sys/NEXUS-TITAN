"""Fit, validate or replay the historical market analyst. Offline research only."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

from nexus_titan.research.fo_agent_study import DATES, run_study


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--phase", required=True, choices=DATES)
    p.add_argument("--profile", required=True, choices=("NIFTY", "BANKNIFTY"))
    p.add_argument("--input", required=True, type=Path)
    p.add_argument("--memory", required=True, type=Path)
    p.add_argument("--csv-sha256")
    args = p.parse_args(argv)
    try:
        report = run_study(args.input, args.profile, args.memory, args.phase, csv_sha256=args.csv_sha256)
    except (ValueError, OSError, ImportError, OverflowError, sqlite3.Error) as exc:
        print(json.dumps({"status": "BLOCKED", "failure_type": type(exc).__name__}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
