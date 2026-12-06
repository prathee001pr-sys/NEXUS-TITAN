"""NEXUS TITAN: local Indian F&O research data intake, never execution.

Read one futures session and a bounded options catalog from a private folder.
Re-use Stage59, Stage44, Stage201 and Stage71. Operator declarations and local
hashes are NOT independent vendor/licence/exchange authentication.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"src"))

from scripts.run_stage26_fo_bundle_preflight import _parsed
from scripts.run_stage44_historical_fo_catalog import _safe_child
from nexus_titan.data.fo_manifest import (
    aware_time as _time, iso_date as _date, read_manifest as _manifest, require_fields as _keys,
)
from nexus_titan.data.bounded_source import read_bounded_regular_file
from nexus_titan.data.historical_fo_catalog import HistoricalContractPartition,preflight_historical_fo_catalog
from nexus_titan.data.instrument_master import PointInTimeContractSpec
from nexus_titan.data.sessions import nse_equity_derivatives_baseline
from nexus_titan.data.stage59_futures_history import Stage59FuturesCSVDeclaration,preflight_stage59_futures_csv
from nexus_titan.data.stage201_fo_catalog_inventory import audit_fo_catalog_inventory
from nexus_titan.data.stage202_fo_contract_master_review import audit_fo_contract_master
from nexus_titan.data.stage71_fo_asof_alignment import align_stage71_fo_research_inputs
from nexus_titan.research.fo_quote_replay import QuoteReplayError, replay_local_option_quotes
from nexus_titan.simulation.options_order_reconciliation import OptionsReconciliationError
from nexus_titan.simulation.options_research_execution import OptionResearchExecutionError
from nexus_titan.research.stage60_purged_oos import Stage60ResearchConfig,inspect_stage60_purged_oos,inspect_origin_regime_diagnostics
from nexus_titan.research.stage61_evidence_scorecard import inspect_stage61_fo_evidence


def _contract(raw):
    required=("symbol","underlying","exchange","segment","lot_size","tick_size","freeze_quantity",
              "effective_from","effective_to","expiry_date","source_reference","source_verified")
    _keys(raw,required,("strike_step","max_lots_per_trade"))
    if raw["source_verified"] is not True:
        raise ValueError("explicit operator contract-source declaration required")
    d=dict(raw)
    for k in ("effective_from","effective_to","expiry_date"):
        d[k]=_date(d[k])
    return PointInTimeContractSpec(**d)


def _futures(raw):
    _keys(raw,("contract","declaration"),("declared_holidays",))
    spec=_contract(raw["contract"])
    req=("dataset_id","filename","expected_sha256","provider_reference","licence_reference",
         "calendar_reference","contract_reference","expected_first","expected_last")
    _keys(raw["declaration"],req,("interval_minutes","coverage_mode","dataset_class_claim"))
    d=dict(raw["declaration"])
    for k in ("expected_first","expected_last"):
        d[k]=_time(d[k])
    declaration=Stage59FuturesCSVDeclaration(**d)
    holidays=raw.get("declared_holidays",[])
    if type(holidays) is not list or len(holidays)>3660:
        raise ValueError("bounded holiday list required")
    return declaration,spec,nse_equity_derivatives_baseline(holidays=frozenset(_date(x) for x in holidays))


def _load_quote_replay(root, replay_name, used):
    try:
        replay_path = _safe_child(root, replay_name)
        plan, plan_digest = _manifest(replay_path)
        depth_path = _safe_child(root, plan["depth_file"])
        if replay_path in used or depth_path in used or replay_path == depth_path:
            raise ValueError("distinct replay inputs required")
        depth, depth_digest = _manifest(depth_path)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise QuoteReplayError("REPLAY_INPUT_FILES") from exc
    if plan.get("depth_sha256") != depth_digest:
        raise QuoteReplayError("REPLAY_DEPTH_DIGEST")
    return plan, depth, ((replay_path, plan_digest), (depth_path, depth_digest))


def run_local_intake(root, *, plan_name="intake.json", max_futures_age_seconds=300,
                     directional_oos=False, oos_profile="diagnostic", quote_replay=None):
    if type(directional_oos) is not bool:
        raise ValueError("explicit boolean directional research selection required")
    if type(oos_profile) is not str or oos_profile not in ("diagnostic","session"):
        raise ValueError("unknown predeclared OOS profile")
    if not directional_oos and oos_profile != "diagnostic":
        raise ValueError("session profile requires explicit directional OOS")
    root=Path(root)
    if not root.is_dir() or any(p.is_symlink() for p in (root,*root.parents)):
        raise ValueError("existing nonlinked local dataset root required")
    root=root.resolve(strict=True)
    plan_path=_safe_child(root,plan_name)
    plan,plan_hash=_manifest(plan_path)
    _keys(plan,("schema","futures","options"))
    if plan["schema"]!="titan.fo.local-intake.v1":
        raise ValueError("unsupported intake schema")
    entries=plan["options"]
    if type(entries) is not list or not 1<=len(entries)<=32:
        raise ValueError("bounded options partitions required")
    all_entries=[plan["futures"],*entries]
    used={plan_path}
    input_manifests=[]
    directories=[]
    for entry in all_entries:
        _keys(entry,("directory","manifest"))
        directory=_safe_child(root,entry["directory"])
        manifest=_safe_child(root,entry["manifest"])
        if not directory.is_dir() or manifest in used or directory in used:
            raise ValueError("duplicate or invalid intake path")
        used.update((directory,manifest))
        raw,sha=_manifest(manifest)
        directories.append(directory)
        input_manifests.append((manifest,raw,sha))
    replay_files = _load_quote_replay(root, quote_replay, used) if quote_replay is not None else None
    fdecl,fc,fcal=_futures(input_manifests[0][1])
    future=preflight_stage59_futures_csv(directories[0],declaration=fdecl,contract=fc,calendar=fcal)
    fmaster=audit_fo_contract_master((fc,),asof=future.first_observed_at.astimezone(fcal.zone).date())
    if not fmaster.accepted_structurally:
        raise ValueError("futures contract review rejected")
    parts=[]
    master_hashes=[fmaster.contract_master_sha256]
    for directory,(_,raw,_) in zip(directories[1:],input_manifests[1:]):
        declaration,contract,calendar=_parsed(raw)
        if contract.underlying!=fc.underlying or declaration.dataset_id==fdecl.dataset_id:
            raise ValueError("inconsistent underlying or repeated dataset identity")
        for stamp in (declaration.declared_start,declaration.declared_end):
            if stamp.utcoffset() is None:
                raise ValueError("timezone-aware options window required")
            master=audit_fo_contract_master((contract,),asof=stamp.astimezone(calendar.zone).date())
            if not master.accepted_structurally:
                raise ValueError("options contract review rejected")
            master_hashes.append(master.contract_master_sha256)
        parts.append(HistoricalContractPartition(directory,declaration,contract,calendar))
    catalog=preflight_historical_fo_catalog(tuple(parts))
    inventory=audit_fo_catalog_inventory(catalog)
    if inventory.accepted_structurally is not True:
        raise ValueError("options inventory rejected")
    aligned=align_stage71_fo_research_inputs(future,catalog,max_futures_age_seconds=max_futures_age_seconds)
    # Stage60 is futures-direction research, not an options P&L backtest.
    # Do not pass the aligned option catalog into its optional full-window
    # coverage check: Stage71 correctly requires a prior completed bar, so an
    # opening-minute snapshot cannot imply complete causal options coverage.
    oos=None
    if directional_oos:
        if oos_profile == "session" and (future.timeframe != "1m" or future.count != 375):
            raise ValueError("session profile requires 375 one-minute futures bars")
        if oos_profile == "session":
            # A complete grid must be verified using the declared calendar, not just a count.
            from dataclasses import replace
            session_decl=replace(fdecl,coverage_mode="FULL_SESSION")
            verified=preflight_stage59_futures_csv(directories[0],declaration=session_decl,contract=fc,calendar=fcal)
            if verified.file_sha256 != future.file_sha256 or verified.candles != future.candles:
                raise ValueError("session data changed during coverage check")
        config=(Stage60ResearchConfig() if oos_profile=="diagnostic" else
                Stage60ResearchConfig(initial_train_bars=60,holdout_bars=30,embargo_bars=5,
                    max_folds=8,minimum_oos_predictions=100))
        r=inspect_stage60_purged_oos(future,contract=fc,calendar=fcal,config=config)
        if (r.source_file_sha256!=future.file_sha256 or r.underlying!=aligned.underlying
                or r.real_fo_backtest_performance_verified is not False
                or r.strategy_promotion_authorized is not False
                or r.live_trading_enabled is not False
                or type(r.live_orders_transmitted) is not int or r.live_orders_transmitted!=0):
            raise ValueError('directional diagnostic scope mismatch')
        score=inspect_stage61_fo_evidence(future,r)
        if (score.local_inputs_structurally_consistent is not True or score.structural_conflicts
                or not score.local_evidence_sha256 or score.production_ready is not False
                or score.global_risk_veto_unbypassable is not False
                or score.strategy_promotion_authorized is not False
                or score.live_trading_enabled is not False
                or type(score.broker_orders_transmitted) is not int or score.broker_orders_transmitted!=0):
            raise ValueError('directional evidence replay rejected')
        oos={'scope':r.implementation_scope,'evidence_sha256':r.local_evidence_digest,
             'profile':oos_profile,'configuration':asdict(config),
             'replay_scorecard_sha256':score.local_evidence_sha256,
             'replay_checks':[{'id':x.check_id,'status':x.status} for x in score.checks],
             'mandatory_release_blockers':list(score.mandatory_release_blockers),
             'missing_evidence':list(score.missing_evidence),
             'execution_or_options_pnl_reconciled':False,
             'global_risk_veto_verified':False,
             'fold_count':len(r.folds),'candidate_labels':r.total_candidate_labels,
             'directional_predictions':r.total_directional_predictions,
             'correct_directions':r.total_correct_directions,
             'hit_rate':str(r.overall_directional_hit_rate) if r.overall_directional_hit_rate is not None else None,
             'sample_sufficient':r.evidence_sample_sufficient,'verdict':r.evidence_verdict,
             'options_pnl_verified':False,'actual_fills_verified':False,
             'strategy_promotion_authorized':False,'live_trading_authorized':False}
        if oos_profile == "session":
            oos["origin_regimes"] = inspect_origin_regime_diagnostics(future, r)
    replay = None
    if replay_files is not None:
        replay_plan, depth, sources = replay_files
        try:
            replay = replay_local_option_quotes(replay_plan, depth, partitions=parts, catalog=catalog, aligned=aligned)
        except QuoteReplayError:
            raise
        except OptionsReconciliationError as exc:
            raise QuoteReplayError("REPLAY_ACCOUNT_RECONCILIATION") from exc
        except OptionResearchExecutionError as exc:
            raise QuoteReplayError("REPLAY_FILL_INPUT") from exc
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            raise QuoteReplayError("REPLAY_MANIFEST") from exc
        replay["plan_sha256"] = sources[0][1]
        replay["depth_sha256"] = sources[1][1]

    # Recheck every originally validated source file and manifest after downstream
    # processing. Existing Stage59/44 budgets cap individual reads. This is
    # cooperative local QA, not an adversarial filesystem guarantee.
    if hashlib.sha256(read_bounded_regular_file(directories[0]/fdecl.filename,2_000_000)).hexdigest()!=future.file_sha256:
        raise ValueError("futures bytes changed during intake")
    for directory,part in zip(directories[1:],catalog.partitions):
        for name,digest in part.preflight.source_file_sha256:
            if hashlib.sha256(read_bounded_regular_file(directory/name,8*1024*1024)).hexdigest()!=digest:
                raise ValueError("options bytes changed during intake")
    if _manifest(plan_path)[1]!=plan_hash or any(_manifest(p)[1]!=h for p,_,h in input_manifests):
        raise ValueError("manifest changed during intake")
    if replay_files is not None:
        for path, digest in sources:
            try:
                current = _manifest(path)[1]
            except (OSError, ValueError, RecursionError) as exc:
                raise QuoteReplayError("REPLAY_SOURCE_CHANGED") from exc
            if current != digest:
                raise QuoteReplayError("REPLAY_SOURCE_CHANGED")
    return {
        **({"quote_replay": replay} if replay is not None else {}),
        "schema":"titan.fo.local-intake-report.v1",
        "status":"STRUCTURAL_QA_PASSED_ONLY",
        "underlying":aligned.underlying,
        "futures_bars":future.count,
        "option_snapshots":catalog.snapshot_count,
        "aligned_observations":aligned.aligned_observation_count,
        "declared_dataset_classes": sorted({fdecl.dataset_class_claim,
                                            *(part.declaration.dataset_class_claim for part in parts)}),
        "futures_sha256":future.file_sha256,
        "options_inventory_sha256":inventory.inventory_sha256,
        "options_source_manifest_sha256":inventory.source_manifest_sha256,
        "alignment_sha256":aligned.input_alignment_sha256,
        "plan_sha256":plan_hash,
        "manifest_sha256":[h for _,_,h in input_manifests],
        "contract_review_sha256":master_hashes,
        "first_option_observed_at":aligned.first_option_observed_at.isoformat(),
        "last_option_observed_at":aligned.last_option_observed_at.isoformat(),
        "vendor_authenticated":False,"licence_authenticated":False,
        "exchange_metadata_authenticated":False,"market_coverage_verified":False,
        "real_market_backtest_verified":False,"paper_order_authorized":False,
        "strategy_promotion_authorized":False,"live_trading_authorized":False,
        "broker_orders_transmitted":0,
        "directional_oos":oos,
    }


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root",required=True,type=Path)
    p.add_argument("--plan",default="intake.json")
    p.add_argument("--max-futures-age-seconds",type=int,default=300)
    p.add_argument("--directional-oos",action="store_true",help="run fixed futures-only purged OOS diagnostic; not P&L")
    p.add_argument("--oos-profile",choices=("diagnostic","session"),default="diagnostic")
    p.add_argument("--quote-replay", metavar="PLAN.json", help="replay one long option using a local plan and observed top-of-book depth")
    a=p.parse_args(argv)
    try:
        report=run_local_intake(a.root,plan_name=a.plan,max_futures_age_seconds=a.max_futures_age_seconds,
                                directional_oos=a.directional_oos,oos_profile=a.oos_profile,quote_replay=a.quote_replay)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError,RuntimeError,RecursionError) as exc:
        reason = {"block_reason": str(exc)} if isinstance(exc, QuoteReplayError) else {}
        print(json.dumps({"status":"BLOCKED","failure_type":type(exc).__name__, **reason,
                          "live_trading_authorized":False,"broker_orders_transmitted":0}))
        return 2
    print(json.dumps(report,sort_keys=True,indent=2,allow_nan=False))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
