"""Describe pinned public legacy source labels without a trading simulation."""
import argparse
from datetime import date
import json

from run_remote_history_audit import SAMPLES
from nexus_titan.data.remote_history_descriptive import fetch_and_describe_session
from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--samples",nargs="+",choices=tuple(SAMPLES),required=True)
    p.add_argument("--date",type=date.fromisoformat,required=True)
    p.add_argument("--allow-network",action="store_true")
    args=p.parse_args(argv)
    try:
        result=fetch_and_describe_session(tuple(SAMPLES[k] for k in args.samples),
                                          session_date=args.date,allow_network=args.allow_network)
    except (RemoteHistoryBlocked,OSError):
        print(json.dumps({"status":"BLOCKED","paper_order_authorized":False,
                          "live_trading_authorized":False,"broker_orders_transmitted":0}))
        return 2
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
