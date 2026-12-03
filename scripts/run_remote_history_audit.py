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
    "DEC2012_NIFTY":GitHubTextPartition(REPO,REV,"2012/DEC2012/NIFTY.txt","42f3c3d5f5ec1979ee95f90fd70a68017cc1d126",397500,"NIFTY"),
    "DEC2012_BANKNIFTY":GitHubTextPartition(REPO,REV,"2012/DEC2012/BANKNIFTY.txt","5c1413a0b5953c739bc34e00d8d56a630f41c708",457500,"BANKNIFTY"),
    "DEC2012_NIFTY_F1":GitHubTextPartition(REPO,REV,"2012/DEC2012/NIFTY_F1.txt","f22e5dbf22648e46ac9628c49d2e6d3e26cba041",462337,"NIFTY_F1"),
    "DEC2012_BANKNIFTY_F1":GitHubTextPartition(REPO,REV,"2012/DEC2012/BANKNIFTY_F1.txt","439e079ea7b84c4e40d577f62a8cbf6b3025a63b",516361,"BANKNIFTY_F1"),
    "JUN2013_NIFTY_F1":GitHubTextPartition(REPO,REV,"2013/JUN2013/NIFTY_F1.txt","f7e57935d7e8a165c96c2b75d0d6b35d889a2ec6",464560,"NIFTY_F1"),
    "JUN2013_BANKNIFTY_F1":GitHubTextPartition(REPO,REV,"2013/JUN2013/BANKNIFTY_F1.txt","7575f7e85e91fc422d3a8727bace111cc0451a2c",518160,"BANKNIFTY_F1"),
    "JUN24_2013_NIFTY_SPOT":GitHubTextPartition(REPO,REV,"2013/24JUN2013/NIFTY.txt","46740bc5baeb8687f9cb2462b14db3afc1acb720",20625,"NIFTY"),
    "JUN24_2013_BANKNIFTY_SPOT":GitHubTextPartition(REPO,REV,"2013/24JUN2013/BANKNIFTY.txt","4a98df53e048baf67bff549e308753e21d52af65",23625,"BANKNIFTY"),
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
