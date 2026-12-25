"""Private local paired F&O sample audit; never places orders."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from screen_fo_vendor_sample import unique_pairs
from nexus_titan.data.fo_vendor_row_screen import MAX_BYTES
from nexus_titan.data.fo_session_pair_audit import MAX_MASTER_BYTES, audit_fo_session_pair, discover_replay_windows
from nexus_titan.data.fo_vendor_sample_screen import VendorSampleBlocked
from nexus_titan.data.bounded_source import read_bounded_regular_file


def bounded(path, limit):
    if any(p.is_symlink() for p in (path,*path.parents)):
        raise VendorSampleBlocked("Linked private source blocked")
    return read_bounded_regular_file(path,limit)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("futures","options","master","futures-map","options-map"):
        p.add_argument("--"+name,type=Path,required=True)
    p.add_argument("--date",type=date.fromisoformat,required=True)
    p.add_argument("--underlying",choices=("NIFTY","BANKNIFTY"),required=True)
    p.add_argument("--max-age",type=int,default=60)
    p.add_argument("--discover-windows",action="store_true",help="list exact consecutive CE/PE quote windows")
    p.add_argument("--window-limit",type=int,default=100)
    a=p.parse_args(argv)
    try:
        if a.discover_windows and a.max_age!=60:
            raise VendorSampleBlocked("Window discovery uses preparation age budget of 60 seconds")
        audit=discover_replay_windows if a.discover_windows else audit_fo_session_pair
        kwargs={"limit":a.window_limit} if a.discover_windows else {"max_completed_age_seconds":a.max_age}
        r=audit(bounded(a.futures,MAX_BYTES),bounded(a.options,MAX_BYTES),
            bounded(a.master,MAX_MASTER_BYTES),
            futures_mapping=json.loads(bounded(a.futures_map,16384),object_pairs_hook=unique_pairs),
            options_mapping=json.loads(bounded(a.options_map,16384),object_pairs_hook=unique_pairs),
            session_date=a.date,underlying=a.underlying,**kwargs)
    except (OSError,ValueError,TypeError,KeyError,ArithmeticError,RecursionError):
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False,
                          "broker_orders_transmitted":0}))
        return 2
    print(json.dumps(r,sort_keys=True,indent=2))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
