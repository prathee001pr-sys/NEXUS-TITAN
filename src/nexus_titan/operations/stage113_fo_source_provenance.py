"""Stage113: in-memory, bounded CSV quote-chunk integrity and provenance QA.

SHA-256 proves a payload matches a caller-declared digest, NOT that its source,
license, historical completeness or market quotes are independently verified.
Never opens a path, executes CSV formulas, makes network requests or writes data.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import csv
import io
import json
import re

from .stage112_fo_contract_master import Stage112Master, Stage112Blocked


class Stage113Blocked(ValueError):
    pass


_HASH = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{1,119}\Z", re.ASCII)
_BASENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.csv\Z", re.ASCII)
_INT = re.compile(r"[0-9]{1,13}\Z", re.ASCII)
_FIELDS = ("contract_id", "observed_at_ist", "bid_paise", "ask_paise", "volume", "open_interest")
_MAX_BYTES = 4 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Stage113SourceManifest:
    dataset_id: str
    file_basename: str
    declared_provider: str
    raw_sha256: str
    declared_byte_count: int
    recorded_at_ist: str
    rights_status: str = "RIGHTS_UNVERIFIED"
    source_kind: str = "LOCAL_UNVERIFIED_FILE"  # or SYNTHETIC_FIXTURE_ONLY
    independently_authenticated: bool = False
    redistribution_permitted_verified: bool = False
    live_trading_enabled: bool = False


@dataclass(frozen=True, slots=True)
class Stage113Quote:
    contract_id: str
    observed_at_ist: str
    bid_paise: int
    ask_paise: int
    volume: int
    open_interest: int


@dataclass(frozen=True, slots=True)
class Stage113Dataset:
    underlying: str
    trading_date: str
    master_sha256: str
    dataset_id: str
    provider_declared: str
    source_kind: str
    raw_sha256: str
    quote_rows: tuple[Stage113Quote, ...]
    row_count: int
    first_asof_ist: str
    last_asof_ist: str
    dataset_sha256: str
    provider_authenticated: bool = False
    market_data_license_verified: bool = False
    quote_origin_verified: bool = False
    live_trading_enabled: bool = False
    verdict: str = "RAW_FILE_STRUCTURAL_INTEGRITY_ONLY_NO_GO"
    source_manifest: Stage113SourceManifest | None = None


def _stamp(s: object) -> datetime:
    if type(s) is not str or len(s) > 40:
        raise Stage113Blocked("Missing bounded canonical IST timestamp")
    try:
        t = datetime.fromisoformat(s)
    except (TypeError, ValueError) as exc:
        raise Stage113Blocked("Invalid quote timestamp") from exc
    if (t.tzinfo is None or t.utcoffset() != timedelta(hours=5, minutes=30)
        or t.isoformat() != s or t.second != 0 or t.microsecond != 0):
        raise Stage113Blocked("Quote timestamp must be exact IST minute")
    return t


def _number(s: object, *, positive=False) -> int:
    if type(s) is not str or not _INT.fullmatch(s):
        raise Stage113Blocked("Only canonical nonnegative integer cells allowed")
    n = int(s)
    if (n == 0 and positive) or n > 10**12:
        raise Stage113Blocked("Quote value outside bounded positive range")
    return n


def review_stage113_csv(
    master: Stage112Master,
    manifest: Stage113SourceManifest,
    raw_bytes: bytes,
) -> Stage113Dataset:
    if (type(master) is not Stage112Master or type(manifest) is not Stage113SourceManifest
        or type(raw_bytes) is not bytes):
        raise Stage113Blocked("Exact typed master, manifest and raw byte payload required")
    if (master.verdict != "LOCAL_CONTRACT_STRUCTURE_ONLY_NO_GO"
        or master.live_trading_enabled is not False
        or master.official_contract_master_verified is not False
        or master.exchange_expiry_verified is not False
        or master.official_lot_history_verified is not False
        or type(master.master_sha256) is not str or not _HASH.fullmatch(master.master_sha256)
        or master.contract_count != len(master.contracts)):
        raise Stage113Blocked("Predecessor master must remain locally unverified")
    try:
        from .stage112_fo_contract_master import review_stage112_master
        if review_stage112_master(master.contracts, trading_date=master.trading_date) != master:
            raise Stage113Blocked("Contract master fingerprint mismatch")
    except Stage112Blocked as exc:
        raise Stage113Blocked("Corrupt predecessor master") from exc
    if (type(manifest.dataset_id) is not str or not _ID.fullmatch(manifest.dataset_id)
        or type(manifest.file_basename) is not str or not _BASENAME.fullmatch(manifest.file_basename)
        or type(manifest.declared_provider) is not str or not _ID.fullmatch(manifest.declared_provider)
        or type(manifest.raw_sha256) is not str or not _HASH.fullmatch(manifest.raw_sha256)
        or type(manifest.declared_byte_count) is not int
        or manifest.rights_status not in ("RIGHTS_UNVERIFIED", "SYNTHETIC_TEST_ONLY")
        or manifest.source_kind not in ("LOCAL_UNVERIFIED_FILE", "SYNTHETIC_FIXTURE_ONLY")
        or manifest.independently_authenticated is not False
        or manifest.redistribution_permitted_verified is not False
        or manifest.live_trading_enabled is not False
        or (manifest.source_kind == "SYNTHETIC_FIXTURE_ONLY")
           != (manifest.rights_status == "SYNTHETIC_TEST_ONLY")):
        raise Stage113Blocked("Unsupported, deceptive or unsafe data provenance")
    if (len(raw_bytes) < 30 or len(raw_bytes) > _MAX_BYTES
        or len(raw_bytes) != manifest.declared_byte_count
        or sha256(raw_bytes).hexdigest() != manifest.raw_sha256):
        raise Stage113Blocked("Raw bytes mismatch caller-declared checksum and size")
    recorded = _stamp(manifest.recorded_at_ist)
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Stage113Blocked("Only UTF-8 CSV accepted") from exc
    if "\x00" in text or len(text.splitlines()) > 10_002:
        raise Stage113Blocked("Binary content or oversized CSV")
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    if reader.fieldnames is None or tuple(reader.fieldnames) != _FIELDS:
        raise Stage113Blocked("Exact six-column CSV schema required")
    keys = {c.contract_id:c for c in master.contracts}
    rows: list[Stage113Quote] = []
    seen: set[tuple[str,str]] = set()
    lo = hi = None
    try:
        for record in reader:
            if len(rows) >= 10_000 or None in record or None in record.values():
                raise Stage113Blocked("Malformed or oversized quote row")
            cid = record["contract_id"]
            if cid not in keys or (cid, record["observed_at_ist"]) in seen:
                raise Stage113Blocked("Unknown contract or duplicate quote timestamp")
            stamp = _stamp(record["observed_at_ist"])
            if stamp.date().isoformat() != master.trading_date or stamp > recorded:
                raise Stage113Blocked("Quote day / ingest time mismatch")
            from datetime import date
            if stamp.date() > date.fromisoformat(keys[cid].expiry_date):
                raise Stage113Blocked("Quote timestamp beyond contract expiry")
            bid = _number(record["bid_paise"], positive=True)
            ask = _number(record["ask_paise"], positive=True)
            vol = _number(record["volume"])
            oi = _number(record["open_interest"])
            if bid > ask or bid % keys[cid].tick_size_paise or ask % keys[cid].tick_size_paise:
                raise Stage113Blocked("Crossed or off-tick quote")
            if ask > 3 * bid:
                raise Stage113Blocked("Excessively wide local quote")
            rows.append(Stage113Quote(cid, stamp.isoformat(), bid, ask, vol, oi))
            seen.add((cid,stamp.isoformat()))
            lo = stamp if lo is None or stamp < lo else lo
            hi = stamp if hi is None or stamp > hi else hi
    except (csv.Error, ValueError) as exc:
        if isinstance(exc, Stage113Blocked):
            raise
        raise Stage113Blocked("Unable to parse bounded CSV safely") from exc
    if not rows or lo is None or hi is None:
        raise Stage113Blocked("No usable quotes in data chunk")
    payload = ["STAGE113_LOCAL_CSV_V1", master.master_sha256, asdict(manifest),
               [asdict(r) for r in sorted(rows, key=lambda x:(x.observed_at_ist,x.contract_id))]]
    digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"),allow_nan=False).encode()).hexdigest()
    return Stage113Dataset(master.underlying, master.trading_date, master.master_sha256,
                           manifest.dataset_id, manifest.declared_provider, manifest.source_kind,
                           manifest.raw_sha256, tuple(rows), len(rows), lo.isoformat(), hi.isoformat(),digest,
                           source_manifest=manifest)


def validate_stage113_dataset(master: Stage112Master, dataset: Stage113Dataset) -> None:
    """Recheck the local structured receipt at downstream boundaries.

    The manifest and parsed quotes are sufficient to reproduce the existing
    content digest, not to reauthenticate the original raw file or its vendor.
    Legacy receipts without their manifest must be rebuilt from raw input.
    """
    if type(master) is not Stage112Master or type(dataset) is not Stage113Dataset:
        raise Stage113Blocked("Exact dataset and master required")
    manifest = dataset.source_manifest
    if (type(manifest) is not Stage113SourceManifest
        or dataset.underlying != master.underlying
        or dataset.trading_date != master.trading_date
        or dataset.master_sha256 != master.master_sha256
        or dataset.dataset_id != manifest.dataset_id
        or dataset.provider_declared != manifest.declared_provider
        or dataset.source_kind != manifest.source_kind
        or dataset.raw_sha256 != manifest.raw_sha256
        or dataset.verdict != "RAW_FILE_STRUCTURAL_INTEGRITY_ONLY_NO_GO"
        or any(getattr(dataset, name) is not False for name in (
            "provider_authenticated", "market_data_license_verified", "quote_origin_verified", "live_trading_enabled"))
        or any(getattr(manifest, name) is not False for name in (
            "independently_authenticated", "redistribution_permitted_verified", "live_trading_enabled"))
        or type(manifest.dataset_id) is not str or not _ID.fullmatch(manifest.dataset_id)
        or type(manifest.declared_provider) is not str or not _ID.fullmatch(manifest.declared_provider)
        or type(manifest.file_basename) is not str or not _BASENAME.fullmatch(manifest.file_basename)
        or type(manifest.raw_sha256) is not str or not _HASH.fullmatch(manifest.raw_sha256)
        or type(manifest.declared_byte_count) is not int or not 30 <= manifest.declared_byte_count <= _MAX_BYTES
        or manifest.rights_status not in ("RIGHTS_UNVERIFIED", "SYNTHETIC_TEST_ONLY")
        or manifest.source_kind not in ("LOCAL_UNVERIFIED_FILE", "SYNTHETIC_FIXTURE_ONLY")
        or (manifest.source_kind == "SYNTHETIC_FIXTURE_ONLY") != (manifest.rights_status == "SYNTHETIC_TEST_ONLY")
        or type(dataset.quote_rows) is not tuple or not 1 <= len(dataset.quote_rows) <= 10_000
        or type(dataset.row_count) is not int or dataset.row_count != len(dataset.quote_rows)
        or type(dataset.dataset_sha256) is not str or not _HASH.fullmatch(dataset.dataset_sha256)):
        raise Stage113Blocked("Dataset receipt metadata or authority mismatch")
    recorded = _stamp(manifest.recorded_at_ist)
    keys = {c.contract_id: c for c in master.contracts}
    seen = set()
    stamps = []
    for q in dataset.quote_rows:
        if type(q) is not Stage113Quote or type(q.contract_id) is not str or q.contract_id not in keys:
            raise Stage113Blocked("Unexpected quote structure or contract")
        stamp = _stamp(q.observed_at_ist)
        if ((q.contract_id, q.observed_at_ist) in seen
            or stamp.date().isoformat() != master.trading_date or stamp > recorded
            or stamp.date().isoformat() > keys[q.contract_id].expiry_date
            or any(type(v) is not int or not 0 <= v <= 10**12 for v in (
                q.bid_paise, q.ask_paise, q.volume, q.open_interest))
            or not 0 < q.bid_paise <= q.ask_paise <= 3 * q.bid_paise
            or q.bid_paise % keys[q.contract_id].tick_size_paise
            or q.ask_paise % keys[q.contract_id].tick_size_paise):
            raise Stage113Blocked("Malformed or duplicate dataset quote")
        seen.add((q.contract_id, q.observed_at_ist))
        stamps.append(stamp)
    if dataset.first_asof_ist != min(stamps).isoformat() or dataset.last_asof_ist != max(stamps).isoformat():
        raise Stage113Blocked("Dataset receipt clock mismatch")
    payload = ["STAGE113_LOCAL_CSV_V1", master.master_sha256, asdict(manifest),
               [asdict(q) for q in sorted(dataset.quote_rows, key=lambda q: (q.observed_at_ist, q.contract_id))]]
    digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    if digest != dataset.dataset_sha256:
        raise Stage113Blocked("Dataset receipt digest mismatch")
