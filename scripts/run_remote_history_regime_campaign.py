"""Run regime and holding-period research over one to five explicitly pinned futures pairs."""
import argparse
import json
from pathlib import Path

from describe_remote_history_month import PAIRS
from run_remote_history_audit import SAMPLES
from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked, fetch_pinned_text
from nexus_titan.research.remote_history_regime_campaign import run_regime_campaign


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pairs", nargs="+", required=True, choices=[k for k in PAIRS if k.endswith("-futures")])
    p.add_argument("--holdout-from", choices=[k for k in PAIRS if k.endswith("-futures")],
                   help="Freeze strategy selection before this declared evaluation month")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--allow-network", action="store_true")
    mode.add_argument("--local-files", nargs="+", type=Path)
    a = p.parse_args(argv)
    declared = [PAIRS[k] for k in a.pairs]
    dates = [m for m, _, _ in declared]
    if (not 1 <= len(dates) <= 5 or dates != sorted(set(dates)) or
            (a.local_files is not None and len(a.local_files) != 2*len(dates))):
        p.error("Use one to five distinct chronological pairs and exactly two files per local pair")
    if a.holdout_from is not None and a.holdout_from not in a.pairs[1:]:
        p.error("--holdout-from must name a later declared pair")
    months = []
    try:
        for i, (month, left, right) in enumerate(declared):
            partitions = []
            for j, key in enumerate((left, right)):
                spec = SAMPLES[key]
                if a.allow_network:
                    raw = fetch_pinned_text(spec, allow_network=True)
                else:
                    with a.local_files[2*i+j].open("rb") as stream:
                        raw = stream.read(spec.byte_count+1)
                partitions.append((spec, raw))
            months.append((month, tuple(partitions)))
        report = run_regime_campaign(tuple(months), holdout_from=PAIRS[a.holdout_from][0] if a.holdout_from else None)
    except (RemoteHistoryBlocked, OSError):
        print(json.dumps(dict(status="BLOCKED", paper_order_authorized=False,
                              live_trading_authorized=False, broker_orders_transmitted=0)))
        return 2
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0 if report["evaluated_days"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
