"""Run NEXUS TITAN offline Indian F&O research from a checkout or zipapp."""
from __future__ import annotations

import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
# The bundled scripts are the same entry points used from a source checkout.
sys.path[:0] = [str(ROOT), str(ROOT / "src"), str(ROOT / "scripts")]

from scripts import research_fo_contract_minutes, run_fo_agent_study, run_fo_session_calibration, inspect_fo_cross_batch_coverage
from scripts import run_fo_cross_batch_calibration
from scripts import prepare_fo_intake, run_fo_local_intake, verify_fo_cash_sequence, reconcile_fo_forward_replay
from scripts import verify_fo_replay_batch, verify_prepared_fo_replay, compare_fo_reference, compare_prepared_fo_reference, compare_fo_reference_batch, inspect_fo_forward_progress
from scripts import screen_fo_vendor_sample, screen_fo_vendor_rows, audit_fo_session_pair, inspect_fo_historical_coverage, review_fo_weakness_hypotheses, inspect_fo_research_memory


def _demo_report():
    sample = Path("examples/fo_quote_replay")
    if ROOT.is_dir():
        return run_fo_local_intake.run_local_intake(ROOT / sample, quote_replay="replay.json")
    with TemporaryDirectory(prefix="titan-fo-demo-") as tmp, ZipFile(ROOT) as archive:
        directory = Path(tmp)
        for name in verify_prepared_fo_replay.FILES:
            target = directory / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read((sample / name).as_posix()))
        return run_fo_local_intake.run_local_intake(directory, quote_replay="replay.json")


def _rupees(paise):
    return f"INR {Decimal(paise).scaleb(-2):,.2f}"


def demo(argv):
    parser = argparse.ArgumentParser(description="Replay the bundled fabricated NIFTY call.")
    parser.add_argument("--json", action="store_true", help="print the full machine-readable evidence")
    args = parser.parse_args(argv)
    try:
        report = _demo_report()
    except (OSError, ValueError, KeyError, BadZipFile):
        print(json.dumps({"status": "BLOCKED", "input_kind": "FABRICATED_DEMO",
                          "broker_orders_transmitted": 0, "live_trading_authorized": False}))
        return 2
    if args.json:
        print(json.dumps({"input_kind": "FABRICATED_DEMO", **report}, indent=2, allow_nan=False))
    else:
        quote = report["quote_replay"]
        print(f"Fabricated NIFTY call | {quote['status']}")
        print(f"Units bought / sold: {quote['entry']['filled_units']} / {quote['exit']['filled_units']}")
        print(f"Starting cash: {_rupees(quote['starting_cash_paise'])}")
        print(f"Estimated fees: {_rupees(quote['estimated_fees_paise'])}")
        print(f"Closed P&L after fees: {_rupees(quote['closed_trade_net_pnl_paise'])}")
        print(f"Ending cash: {_rupees(quote['ending_cash_paise'])}")
        print(f"Broker orders transmitted: {report['broker_orders_transmitted']}")
    return 0


COMMANDS = {
    "session-calibration": (run_fo_session_calibration.main, "fit and evaluate frozen multi-session directional calibration"),
    "agent-study": (run_fo_agent_study.main, "fit and review the historical market analyst in private SQLite"),
    "contract-minutes": (research_fo_contract_minutes.main, "evaluate historical contract minute observations"),
    "demo": (demo, "run the bundled fabricated NIFTY trade"),
    "screen-header": (screen_fo_vendor_sample.main, "screen private vendor header coverage"),
    "screen-rows": (screen_fo_vendor_rows.main, "validate bounded private vendor rows"),
    "audit-pair": (audit_fo_session_pair.main, "audit private futures/options and declared contract master"),
    "prepare": (prepare_fo_intake.main, "normalize a private futures/options CSV pair"),
    "intake": (run_fo_local_intake.main, "inspect local futures and options or replay their quotes"),
    "verify": (verify_prepared_fo_replay.main, "verify and replay one pinned prepared bundle"),
    "batch": (verify_fo_replay_batch.main, "replay independent cases with separate starting balances"),
    "sequence": (verify_fo_cash_sequence.main, "carry cash between flat cases and report results"),
    "compare-reference": (compare_fo_reference.main, "compare a closed replay with a pinned private reference"),
    "compare-prepared-reference": (compare_prepared_fo_reference.main, "fresh replay and private source document comparison"),
    "compare-reference-batch": (compare_fo_reference_batch.main, "compare pinned private references across sessions"),
    "research-memory": (inspect_fo_research_memory.main, "rebuild pinned private research history"),
    "weakness-review": (review_fo_weakness_hypotheses.main, "review one-change hypotheses against a later cohort"),
    "cross-batch-coverage": (inspect_fo_cross_batch_coverage.main, "audit larger pinned private session inventories"),
    "cross-batch-calibration": (run_fo_cross_batch_calibration.main, "fit and evaluate one market from pinned coverage indexes"),
    "historical-coverage": (inspect_fo_historical_coverage.main, "audit declared private historical sessions"),
    "forward-reconcile": (reconcile_fo_forward_replay.main, "reconcile forward claims against fresh selected replays"),
    "forward-progress": (inspect_fo_forward_progress.main, "inspect private forward session progress"),
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return demo([])
    parser = argparse.ArgumentParser(description=__doc__, epilog="Use COMMAND --help for its inputs.")
    parser.add_argument("command", choices=COMMANDS,
                        help="; ".join(f"{name}: {info[1]}" for name, info in COMMANDS.items()))
    args = parser.parse_args(argv[:1])
    return COMMANDS[args.command][0](argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
