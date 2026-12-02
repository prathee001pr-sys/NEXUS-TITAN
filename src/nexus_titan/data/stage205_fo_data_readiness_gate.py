"""Stage 205: Indian F&O dataset intake checkpoint, fail-closed for real-world use.

Structural QA is not exchange, provider, licence or production backtest proof.
This function never authorizes real-market performance claims or any trades.
"""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import re
from datetime import datetime

from .stage201_fo_catalog_inventory import FOCatalogInventoryReceipt
from .stage202_fo_contract_master_review import FOContractMasterReceipt
from .stage203_fo_source_integrity import FOSourceIntegrityReceipt
from .stage204_fo_temporal_embargo import FOTemporalEmbargoReceipt
from .stage200_synthetic_no_go_gate import SyntheticNoGoReceipt

_HEX = re.compile(r'[0-9a-f]{64}\Z')


@dataclass(frozen=True, slots=True)
class FODataReadinessReceipt:
    eligible_for_internal_manual_dataset_review: bool
    linked_evidence_sha256: str
    blockers: tuple[str, ...]
    independent_vendor_authenticated: bool = False
    source_licence_authenticated: bool = False
    exchange_metadata_authenticated: bool = False
    exchange_calendar_authenticated: bool = False
    real_historical_data_verified: bool = False
    real_market_backtest_verified: bool = False
    live_trading_authorized: bool = False
    autonomous_execution_authorized: bool = False
    strategy_promotion_authorized: bool = False


def evaluate_fo_data_readiness(
    *, inventory: FOCatalogInventoryReceipt, contracts: FOContractMasterReceipt,
    sources: FOSourceIntegrityReceipt, temporal: FOTemporalEmbargoReceipt,
    synthetic_baseline: SyntheticNoGoReceipt,
    live_requested: bool = False, autonomous_requested: bool = False,
    promotion_requested: bool = False,
) -> FODataReadinessReceipt:
    def digest(s: object) -> bool:
        return isinstance(s, str) and bool(_HEX.fullmatch(s))

    # Dataclass receipts are caller-provided and may be forged.  Dict-based
    # time-window pairing must never silently discard duplicate dataset keys.
    def unique_ids(ids: object) -> bool:
        return (type(ids) is tuple and 1 <= len(ids) <= 128
                and all(type(x) is str and
                        re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', x)
                        for x in ids)
                and len(set(ids)) == len(ids))

    def unique_windows(ids: object, windows: object) -> bool:
        if (not unique_ids(ids) or type(windows) is not tuple
                or len(windows) != len(ids)
                or any(type(w) is not tuple or len(w) != 3
                       or type(w[0]) is not str or type(w[1]) is not str
                       or type(w[2]) is not str
                       or not 1 <= len(w[1]) <= 64
                       or not 1 <= len(w[2]) <= 64 for w in windows)):
            return False
        names = [w[0] for w in windows]
        return len(set(names)) == len(names) and set(names) == set(ids)

    def valid_underlyings(values: object) -> bool:
        return (type(values) is tuple and 1 <= len(values) <= 2
                and all(type(v) is str and v in ('NIFTY', 'BANKNIFTY') for v in values)
                and len(set(values)) == len(values))

    checks = {
        'unique source and holdout dataset identities':
            type(inventory) is FOCatalogInventoryReceipt
            and type(sources) is FOSourceIntegrityReceipt
            and type(temporal) is FOTemporalEmbargoReceipt
            and unique_ids(sources.dataset_ids)
            and unique_windows(inventory.dataset_ids, inventory.observation_windows)
            and unique_windows(temporal.dataset_ids, temporal.observation_windows),
        'bounded typed data counts':
            type(inventory) is FOCatalogInventoryReceipt
            and type(sources) is FOSourceIntegrityReceipt
            and type(temporal) is FOTemporalEmbargoReceipt
            and type(inventory.snapshot_count) is int
            and 1 <= inventory.snapshot_count <= 20_000
            and type(sources.file_count) is int
            and 1 <= sources.file_count <= 128
            and type(temporal.train_count) is int
            and type(temporal.holdout_count) is int
            and temporal.train_count >= 2 and temporal.holdout_count >= 2
            and temporal.train_count + temporal.holdout_count <= 10_000,
        'external verification flags cannot be self-attested':
            type(inventory) is FOCatalogInventoryReceipt
            and type(contracts) is FOContractMasterReceipt
            and type(sources) is FOSourceIntegrityReceipt
            and type(temporal) is FOTemporalEmbargoReceipt
            and inventory.external_market_source_verified is False
            and inventory.historical_coverage_verified is False
            and contracts.official_exchange_circulars_authenticated is False
            and sources.licensed_vendor_authenticated is False
            and sources.exchange_source_authenticated is False
            and temporal.upstream_feature_leakage_audited is False,
        'linked Stage201 catalog': type(inventory) is FOCatalogInventoryReceipt
            and inventory.accepted_structurally is True and not inventory.blockers
            and digest(inventory.inventory_sha256)
            and type(inventory.snapshot_count) is int and inventory.snapshot_count > 0
            and unique_windows(inventory.dataset_ids, inventory.observation_windows)
            and inventory.live_trading_authorized is False
            and digest(inventory.source_manifest_sha256)
            and valid_underlyings(inventory.underlyings),
        'Stage202 contract metadata': type(contracts) is FOContractMasterReceipt
            and contracts.accepted_structurally is True and not contracts.blockers
            and digest(contracts.contract_master_sha256) and valid_underlyings(contracts.underlyings)
            and contracts.live_trading_authorized is False,
        'contract underlying matches catalog': type(inventory) is FOCatalogInventoryReceipt
            and type(contracts) is FOContractMasterReceipt
            and valid_underlyings(inventory.underlyings)
            and valid_underlyings(contracts.underlyings)
            and set(inventory.underlyings).issubset(set(contracts.underlyings)),
        'Stage203 on-disk source bytes': type(sources) is FOSourceIntegrityReceipt
            and sources.accepted_byte_integrity is True and not sources.blockers
            and digest(sources.source_sha256)
            and type(sources.file_count) is int and sources.file_count > 0
            and sources.live_trading_authorized is False and digest(sources.source_manifest_sha256),
        'Stage201/203 source hashes agree': type(inventory) is FOCatalogInventoryReceipt
            and type(sources) is FOSourceIntegrityReceipt
            and bool(inventory.source_manifest_sha256)
            and inventory.source_manifest_sha256 == sources.source_manifest_sha256,
        'Stage204 holdout and embargo': type(temporal) is FOTemporalEmbargoReceipt
            and temporal.accepted_structurally is True and not temporal.blockers
            and digest(temporal.temporal_sha256)
            and type(temporal.train_count) is int and temporal.train_count >= 2
            and type(temporal.holdout_count) is int and temporal.holdout_count >= 2
            and temporal.live_trading_authorized is False
            and unique_windows(temporal.dataset_ids, temporal.observation_windows),
        'same dataset IDs across checks': type(inventory) is FOCatalogInventoryReceipt
            and type(sources) is FOSourceIntegrityReceipt and type(temporal) is FOTemporalEmbargoReceipt
            and bool(inventory.dataset_ids) and inventory.dataset_ids == sources.dataset_ids == temporal.dataset_ids,
        'Stage200 synthetic-only NO-GO baseline': type(synthetic_baseline) is SyntheticNoGoReceipt
            and synthetic_baseline.eligible_for_offline_synthetic_review is True
            and not synthetic_baseline.blockers and digest(synthetic_baseline.synthetic_evidence_sha256)
            and synthetic_baseline.live_trading_authorized is False
            and synthetic_baseline.autonomous_execution_authorized is False
            and synthetic_baseline.strategy_promotion_authorized is False,
        'live trading prohibited': live_requested is False,
        'autonomous execution prohibited': autonomous_requested is False,
        'strategy promotion prohibited': promotion_requested is False,
    }
    # Compare timezone-aware ISO UTC windows only after typed receipts exist.
    bounds_ok = False
    if (type(inventory) is FOCatalogInventoryReceipt and type(temporal) is FOTemporalEmbargoReceipt
            and unique_windows(inventory.dataset_ids, inventory.observation_windows)
            and unique_windows(temporal.dataset_ids, temporal.observation_windows)):
        try:
            catalog_bounds = {ds: (datetime.fromisoformat(start),datetime.fromisoformat(end))
                              for ds,start,end in inventory.observation_windows}
            test_bounds = {ds: (datetime.fromisoformat(start),datetime.fromisoformat(end))
                           for ds,start,end in temporal.observation_windows}
            bounds_ok = (set(catalog_bounds)==set(test_bounds)
                         and all(catalog_bounds[ds][0].utcoffset() is not None
                                 and test_bounds[ds][0].utcoffset() is not None
                                 and catalog_bounds[ds][1].utcoffset() is not None
                                 and test_bounds[ds][1].utcoffset() is not None
                                 and catalog_bounds[ds][0] <= test_bounds[ds][0] <= test_bounds[ds][1] <= catalog_bounds[ds][1]
                                 for ds in catalog_bounds))
        except (ValueError, TypeError, KeyError, OverflowError):
            pass
    checks['holdout timestamps inside catalog windows'] = bounds_ok
    blockers = tuple(name for name, valid in checks.items() if not valid)
    evidence = ''
    if not blockers:
        body = {'stage201':inventory.inventory_sha256, 'stage202':contracts.contract_master_sha256,
                'stage203':sources.source_sha256, 'stage204':temporal.temporal_sha256,
                'stage200':synthetic_baseline.synthetic_evidence_sha256,
                'scope':'manual_internal_structural_qa_only'}
        evidence = hashlib.sha256(json.dumps(body,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return FODataReadinessReceipt(not blockers, evidence, blockers)
