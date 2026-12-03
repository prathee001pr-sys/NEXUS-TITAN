"""Prepare a private unverified research bundle in a new directory."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from audit_fo_session_pair import bounded
from screen_fo_vendor_sample import unique_pairs
from nexus_titan.data.fo_prepare_intake import prepare_fo_intake, write_prepared_bundle
from nexus_titan.data.fo_vendor_row_screen import MAX_BYTES
from nexus_titan.data.fo_session_pair_audit import MAX_MASTER_BYTES


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("futures","options","master","futures-map","options-map","plan","output"):
        p.add_argument("--"+name,type=Path,required=True)
    p.add_argument("--date",type=date.fromisoformat,required=True)
    p.add_argument("--underlying",choices=("NIFTY","BANKNIFTY"),required=True)
    p.add_argument("--verify-replay",action="store_true",
                   help="also run isolated pinned research replay; no orders")
    a=p.parse_args(argv)
    def read_json(path):
        return json.loads(bounded(path,131072),object_pairs_hook=unique_pairs)
    digest=None
    try:
        destination = a.output.resolve()
        # A portable zipapp can also be invoked from inside a TITAN checkout.
        in_titan_checkout = any(
            (parent / "scripts/prepare_fo_intake.py").is_file()
            and (parent / "src/nexus_titan").is_dir()
            for parent in (destination, *destination.parents)
        )
        if destination.is_relative_to(ROOT) or in_titan_checkout:
            raise ValueError("Private output must be outside repository")
        if a.output.exists() or a.output.is_symlink() or any(x.is_symlink() for x in a.output.parents):
            raise ValueError("New private output directory required")
        files=prepare_fo_intake(bounded(a.futures,MAX_BYTES),bounded(a.options,MAX_BYTES),
            bounded(a.master,MAX_MASTER_BYTES),futures_mapping=read_json(a.futures_map),
            options_mapping=read_json(a.options_map),session_date=a.date,
            underlying=a.underlying,plan=read_json(a.plan))
        digest=write_prepared_bundle(a.output,files)
        report={"status":"PREPARED_UNVERIFIED_RESEARCH_ONLY","files":len(files),
                "preparation_evidence_sha256":digest,"paper_order_authorized":False,
                "live_trading_authorized":False,"broker_orders_transmitted":0}
        if a.verify_replay:
            from verify_prepared_fo_replay import run_prepared_replay
            replay=run_prepared_replay(a.output,expected_evidence_sha256=digest)
            report.update(status="OFFLINE_RESEARCH_REPLAY_ONLY",verified_replay=replay)
        print(json.dumps(report,sort_keys=True,indent=2,allow_nan=False))
        return 0
    except (OSError,ValueError,TypeError,KeyError,OverflowError,RecursionError):
        print(json.dumps({"status":"BLOCKED","preparation_evidence_sha256":digest,
                          "paper_order_authorized":False,"live_trading_authorized":False,
                          "broker_orders_transmitted":0}))
        return 2


if __name__=="__main__":
    raise SystemExit(main())
