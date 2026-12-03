"""Explicit remote source shape inspection; no historical data written to disk."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from nexus_titan.data.remote_history_inspection import (
    GitHubTextPartition,RemoteHistoryBlocked,fetch_pinned_text,audit_text_partition,
)

# Actual metadata inspected at this exact upstream commit. Not a license grant.
REV="906fc2378b82e50de78f62844a3ecb3f9306a85d"
REPO="mlayek21/nifty-banknifty_data"
SAMPLES={
    "NIFTY_F2":GitHubTextPartition(REPO,REV,"2013/24JUN2013/NIFTY_F2.txt",
                              "0e34f9f390fff663d7984d1c9cbc65d977265fea",23032,"NIFTY_F2"),
    "NIFTY":GitHubTextPartition(REPO,REV,"2013/24JUN2013/NIFTY_F1.txt",
                              "25b0b900596d090b3d9d0689a7d9e121faf58e2a",23251,"NIFTY_F1"),
    "BANKNIFTY":GitHubTextPartition(REPO,REV,"2013/24JUN2013/BANKNIFTY_F1.txt",
                                  "5bcdf36d1da88399d28ddc59bc200042795f34f0",25891,"BANKNIFTY_F1"),
}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sample",choices=tuple(SAMPLES),required=True)
    p.add_argument("--allow-network",action="store_true",
                   help="explicit public source inspection, not trading or data usage approval")
    p.add_argument("--date",type=date.fromisoformat,default=None)
    a=p.parse_args(argv)
    try:
        spec=SAMPLES[a.sample]
        report=audit_text_partition(spec,fetch_pinned_text(spec,allow_network=a.allow_network),
                                    session_date=a.date)
    except (RemoteHistoryBlocked,OSError) as exc:
        print(json.dumps({"status":"BLOCKED","failure_type":type(exc).__name__,
                          "live_trading_authorized":False,"broker_orders_transmitted":0}))
        return 2
    print(json.dumps(report,sort_keys=True,indent=2,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
