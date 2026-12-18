"""Review bounded v4 spot-proxy results without extracting ZIPs or opening learning DBs."""
import argparse
import csv
import hashlib
import io
import json
import math
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nexus_titan.data.bounded_source import read_bounded_regular_file


def unique(entries):
    obj = dict(entries)
    if len(obj) != len(entries):
        raise ValueError("Duplicate manifest key")
    return obj


def review(path):
    raw = read_bounded_regular_file(path, 64 * 1024 * 1024)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        if len(names) > 100 or len(set(names)) != len(names):
            raise ValueError("Ambiguous archive")

        def read(name):
            if archive.getinfo(name).file_size > 4 * 1024 * 1024:
                raise ValueError("Review input too large")
            return archive.read(name)

        manifest = json.loads(read("TITAN-v4-MANIFEST.json"), object_pairs_hook=unique)
        if any(manifest.get(k) is not False for k in ("paper", "live", "promotion")):
            raise ValueError("Unexpected archive permissions")

        def checked(name):
            content = read(name)
            if hashlib.sha256(content).hexdigest() != manifest["outputs"][name]:
                raise ValueError("Archive checksum mismatch")
            return content

        audit = json.loads(checked("TITAN-v4-DATA-AUDIT.json"), object_pairs_hook=unique)
        ranking = checked("TITAN-v4-STRATEGY-RANKING.csv")
    reader = csv.DictReader(io.StringIO(ranking.decode("utf-8-sig")), strict=True)
    if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError("Invalid ranking columns")
    splits = {"development": {}, "terminal": {}}
    for row in reader:
        if None in row or row["evidence"] != "EXPLORATORY_SPOT_PROXY":
            raise ValueError("Expected index proxy evidence")
        split = splits[row["split"]]
        key = (int(row["minutes"]), row["strategy"], int(row["capital"]))
        gross, cost, net = (float(row[k]) for k in ("gross", "cost", "net"))
        trades = int(row["trades"])
        if (key in split or key[0] <= 0 or not key[1] or key[2] <= 0 or trades < 0
                or not all(math.isfinite(v) for v in (gross, cost, net)) or cost < 0
                or not math.isclose(gross - cost, net, rel_tol=1e-10, abs_tol=1e-6)):
            raise ValueError("Invalid or unreconciled strategy result")
        split[key] = (net, trades)
    dev, terminal = splits.values()
    if not dev or not terminal:
        raise ValueError("Incomplete ranking")
    metrics = {}
    for period in sorted({k[0] for k in terminal}):
        active = [k for k, (_, n) in terminal.items() if k[0] == period and n and k[1] != "CASH"]
        metrics[str(period)] = dict(active=len(active), positive_net=sum(terminal[k][0] > 0 for k in active),
                                    matched_development=sum(k in dev for k in active),
                                    profitable_both=sum(k in dev and dev[k][0] > 0 and terminal[k][0] > 0
                                                        for k in active))
    counts = {k: audit[k] for k in ("shared_sessions", "aligned_index_candles_each")}
    if any(type(v) is not int or v < 0 for v in counts.values()):
        raise ValueError("Invalid audit counts")
    return dict(schema="titan.spot.archive-review.v1", source_sha256=hashlib.sha256(raw).hexdigest(),
                research_only=True, live_trading_authorized=False, paper_order_authorized=False,
                weight_change_authorized=False, strategy_promotion_authorized=False,
                broker_orders_transmitted=0, derivatives_verified=False, real_market_data_verified=False,
                source="EXPLORATORY_SPOT_PROXY", reported_counts=counts, by_minutes=metrics,
                development_rows=len(dev), terminal_rows=len(terminal),
                unmatched_terminal=len(terminal.keys()-dev.keys()), unmatched_development=len(dev.keys()-terminal.keys()),
                limitations=["Internal hashes checked for audit and ranking only. Issuer unverified.",
                             "Rows are correlated capital and strategy variants. No contract fills or fresh replay."])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, required=True, help="Path to the local results ZIP")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    payload = json.dumps(review(args.csv), allow_nan=False)
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(payload)
