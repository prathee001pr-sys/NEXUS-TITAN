"""Bounded paired monthly source inspection; no data persistence or trades."""
import argparse
from datetime import date
import json

from run_remote_history_audit import SAMPLES
from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked
from nexus_titan.data.remote_history_monthly import fetch_and_describe_month

PAIRS={
    "jul2013-futures":(date(2013,7,1),"JUL2013_NIFTY_F1","JUL2013_BANKNIFTY_F1"),
    "aug2013-futures":(date(2013,8,1),"AUG2013_NIFTY_F1","AUG2013_BANKNIFTY_F1"),
    "sep2013-futures":(date(2013,9,1),"SEP2013_NIFTY_F1","SEP2013_BANKNIFTY_F1"),
    "dec2012-futures":(date(2012,12,1),"DEC2012_NIFTY_F1","DEC2012_BANKNIFTY_F1"),
    "dec2012-spot":(date(2012,12,1),"DEC2012_NIFTY","DEC2012_BANKNIFTY"),
    "jun2013-futures":(date(2013,6,1),"JUN2013_NIFTY_F1","JUN2013_BANKNIFTY_F1"),
}


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pair",choices=tuple(PAIRS),required=True)
    p.add_argument("--allow-network",action="store_true")
    a=p.parse_args(argv)
    month,left,right=PAIRS[a.pair]
    try:
        report=fetch_and_describe_month((SAMPLES[left],SAMPLES[right]),month=month,
                                       allow_network=a.allow_network)
    except (RemoteHistoryBlocked,OSError):
        print(json.dumps({"status":"BLOCKED","paper_order_authorized":False,
                          "live_trading_authorized":False,"broker_orders_transmitted":0}))
        return 2
    print(json.dumps(report,sort_keys=True,indent=2,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
