"""Run fixed retrospective label diagnostics, not an F&O backtest."""
import argparse
import json

from describe_remote_history_month import PAIRS
from run_remote_history_audit import SAMPLES
from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked
from nexus_titan.research.remote_history_directional import fetch_and_diagnose_month


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pair",choices=tuple(PAIRS),required=True)
    p.add_argument("--allow-network",action="store_true")
    a=p.parse_args(argv)
    month,left,right=PAIRS[a.pair]
    try:
        report=fetch_and_diagnose_month((SAMPLES[left],SAMPLES[right]),month=month,
                                       allow_network=a.allow_network)
    except (RemoteHistoryBlocked,OSError):
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False}))
        return 2
    print(json.dumps(report,indent=2,sort_keys=True,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
