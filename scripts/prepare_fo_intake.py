"""Prepare a private unverified research bundle in a new directory."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"src"))
from audit_fo_session_pair import bounded
from screen_fo_vendor_sample import unique_pairs
from nexus_titan.data.fo_prepare_intake import prepare_fo_intake
from nexus_titan.data.fo_vendor_row_screen import MAX_BYTES
from nexus_titan.data.fo_session_pair_audit import MAX_MASTER_BYTES


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("futures","options","master","futures-map","options-map","plan","output"):
        p.add_argument("--"+name,type=Path,required=True)
    p.add_argument("--date",type=date.fromisoformat,required=True)
    p.add_argument("--underlying",choices=("NIFTY","BANKNIFTY"),required=True)
    a=p.parse_args(argv)
    def read_json(path):
        return json.loads(bounded(path,131072),object_pairs_hook=unique_pairs)
    try:
        if a.output.exists() or a.output.is_symlink() or any(x.is_symlink() for x in a.output.parents):
            raise ValueError("New private output directory required")
        files=prepare_fo_intake(bounded(a.futures,MAX_BYTES),bounded(a.options,MAX_BYTES),
            bounded(a.master,MAX_MASTER_BYTES),futures_mapping=read_json(a.futures_map),
            options_mapping=read_json(a.options_map),session_date=a.date,
            underlying=a.underlying,plan=read_json(a.plan))
        a.output.mkdir(mode=0o700)
        # Evidence is last. If an OS write fails, the partial folder is not valid.
        for name,payload in files.items():
            target=a.output/name
            target.parent.mkdir(mode=0o700,exist_ok=True)
            with target.open("xb") as f:
                f.write(payload)
        print(json.dumps({"status":"PREPARED_UNVERIFIED_RESEARCH_ONLY","files":len(files),
                          "live_trading_authorized":False,"broker_orders_transmitted":0}))
        return 0
    except (OSError,ValueError,TypeError,OverflowError,RecursionError):
        print(json.dumps({"status":"BLOCKED","live_trading_authorized":False,
                          "broker_orders_transmitted":0}))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
