"""Stage55: bounded, single-SQLite synthetic BUY lifecycle experiment.

ONE transaction domain contains the simulated BUY intent, reserved budget,
partial fill settlements, and cancellation release. It is *not connected* to
the existing Stage43/19/49/53 books, broker APIs, exchange prices, signed
approvals or global Risk & Veto. Its synthetic observations can be forged by
callers; no cash or order here authorizes trading.

Unkeyed hash-chain and head replay detect ordinary damage, not tampering by
someone who can rewrite all SQLite bytes. All prices/fees are integer cents.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from nexus_titan.core.config import deployment_paper_entries_blocked, GLOBAL_PAPER_CUTOVER_NOT_VERIFIED
from nexus_titan.operations.fo_risk_boundary import (
    SyntheticFOOperation, SyntheticFORiskBoundary, SyntheticFORiskBlocked,
    SyntheticFORiskPermit,
)
from nexus_titan.operations.synthetic_option_positions import (
    SyntheticCloseAccounting, SyntheticCloseAuthorization, SyntheticCloseRequest,
    allocate_entry_costs, validate_close_position, verify_close_authorization,
    value_positions,
)

_MAX_CENTS = 900_000_000_000_000
_MAX_EVENTS = 500
_GENESIS = "0" * 64
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}\Z", re.ASCII)
_SYMBOL = re.compile(r"[A-Z][A-Z0-9._-]{0,29}\Z", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


@dataclass(frozen=True, slots=True)
class Stage82LocalSyntheticRiskState:
    account_id: str
    kill_switch_active: bool
    risk_revision: int
    book_revision: int
    local_integrity_verified: bool = True
    authenticated_risk_authority: bool = False
    globally_unbypassable: bool = False
    live_trading_enabled: bool = False
    broker_orders_transmitted: int = 0
    verdict: str = "STAGE82_LOCAL_SQLITE_KILL_SWITCH_ONLY_NO_GO"


@dataclass(frozen=True, slots=True)
class Stage83LocalSyntheticOrder:
    order_id: str
    symbol: str
    state: str
    quantity: int
    filled_quantity: int
    unfilled_quantity: int
    open_hold_cents: int
    limit_price_cents: int = 0
    paid_notional_cents: int = 0
    paid_fees_cents: int = 0
    closed_quantity: int = 0
    open_quantity: int = 0
    remaining_premium_cents: int = 0
    remaining_entry_fees_cents: int = 0
    entry_fees_cents: int = 0
    exit_fees_cents: int = 0
    exit_proceeds_cents: int = 0
    realized_gross_pnl_cents: int = 0
    realized_net_pnl_cents: int = 0
    contract_sha256: str = ''
    option_type: str = ''
    lot_size: int = 0
    last_fill_epoch: int = 0
    closing_events: tuple[SyntheticCloseAccounting,...] = ()
    underlying: str = ""


@dataclass(frozen=True, slots=True)
class SyntheticFORealizedRisk:
    realized_loss_bps: int
    current_drawdown_bps: int
    maximum_drawdown_bps: int
    consecutive_closed_losses: int


def _realized_risk(orders, starting_cents):
    steps = sorted(step for order in orders.values() for step in order["realized_steps"])
    equity = peak = starting_cents
    drawdown = maximum_drawdown = streak = 0
    for _, net, closed_parent_pnl in steps:
        equity += net
        peak = max(peak, equity)
        # Round exposure metrics upward, consistent with the Stage76 budget
        # screen. Never display a positive realized loss as zero basis points.
        drawdown = ((peak - equity) * 10000 + peak - 1) // peak
        maximum_drawdown = max(maximum_drawdown, drawdown)
        if closed_parent_pnl is not None:
            streak = streak + 1 if closed_parent_pnl < 0 else 0
    loss = (max(0, starting_cents - equity) * 10000 + starting_cents - 1) // starting_cents
    return SyntheticFORealizedRisk(loss, drawdown, maximum_drawdown, streak)


def _realized_veto_reasons(realized, policy):
    """Same selected-book realized thresholds for mutation and read-only display."""
    if (type(realized) is not SyntheticFORealizedRisk
            or any(type(v) is not int or not 0 <= v <= 10000 for v in (
                realized.realized_loss_bps, realized.current_drawdown_bps,
                realized.maximum_drawdown_bps, realized.consecutive_closed_losses))
            or realized.current_drawdown_bps > realized.maximum_drawdown_bps):
        raise Stage55SyntheticBookBlocked("Malformed realized risk metrics")
    reasons = []
    if realized.realized_loss_bps >= policy.max_daily_loss_bps:
        reasons.append("Locally realized session loss vetoes additional exposure")
    if realized.current_drawdown_bps >= policy.max_drawdown_bps:
        reasons.append("Journal-derived realized drawdown vetoes additional exposure")
    if realized.consecutive_closed_losses >= policy.max_consecutive_losses:
        reasons.append("Journal-derived closed loss streak vetoes additional exposure")
    return tuple(reasons)


@dataclass(frozen=True, slots=True)
class Stage83LocalSyntheticLedgerSnapshot:
    account_id: str
    initial_cents: int
    cash_cents: int
    reserved_cents: int
    available_cents: int
    paid_notional_cents: int
    paid_fees_cents: int
    journal_revision: int
    journal_tip: str
    kill_switch_active: bool
    risk_revision: int
    orders: tuple[Stage83LocalSyntheticOrder, ...]
    ledger_scope_sha256: str = ""
    local_integrity_verified: bool = True
    cross_ledger_authority_verified: bool = False
    real_market_data_authenticated: bool = False
    paper_order_authorized: bool = False
    live_trading_enabled: bool = False
    broker_orders_transmitted: int = 0
    verdict: str = "STAGE83_ONE_SQLITE_SYNTHETIC_LEDGER_ONLY_NO_GO"
    exit_proceeds_cents: int = 0
    entry_fees_cents: int = 0
    exit_fees_cents: int = 0
    remaining_cost_basis_cents: int = 0
    realized_gross_pnl_cents: int = 0
    realized_net_pnl_cents: int = 0
    gross_entry_commitment_cents: int = 0
    realized_risk: SyntheticFORealizedRisk | None = None


class Stage55SyntheticBookBlocked(PermissionError):
    """Fail-closed local synthetic accounting refusal; no broker order."""


@dataclass(frozen=True, slots=True)
class Stage55SyntheticPolicy:
    max_single_reserve_bps: int = 2000
    max_open_reserve_bps: int = 5000

    def __post_init__(self) -> None:
        if (type(self.max_single_reserve_bps) is not int
                or type(self.max_open_reserve_bps) is not int
                or not 1 <= self.max_single_reserve_bps <= 10000
                or not 1 <= self.max_open_reserve_bps <= 10000
                or self.max_single_reserve_bps > self.max_open_reserve_bps):
            raise Stage55SyntheticBookBlocked("Invalid synthetic reserve policy basis points")


@dataclass(frozen=True, slots=True)
class Stage55SyntheticReceipt:
    account_id: str
    operation_id: str
    order_id: str
    event_kind: str
    order_state: str
    filled_quantity: int
    cash_cents: int
    open_reserved_cents: int
    available_cents: int
    revision: int
    journal_tip: str
    synthetic_only: bool = True
    trading_authority: bool = False
    live_orders_transmitted: int = 0
    replayed: bool = False
    close_accounting: SyntheticCloseAccounting | None = None
    position_state: str = 'NO_POSITION'


@dataclass(frozen=True, slots=True)
class Stage55SyntheticStatus:
    account_id: str
    initial_cents: int
    cash_cents: int | None
    open_reserved_cents: int | None
    available_cents: int | None
    paid_notional_cents: int | None
    paid_fees_cents: int | None
    total_orders: int | None
    pending_orders: int | None
    partially_filled_orders: int | None
    filled_orders: int | None
    cancelled_orders: int | None
    revision: int | None
    journal_tip: str | None
    local_integrity_verified: bool
    blockers: tuple[str, ...]
    synthetic_only: bool = True
    real_broker_fill_evidence_verified: bool = False
    existing_virtual_research_books_integrated: bool = False
    cross_database_atomicity_verified: bool = False
    external_human_identity_verified: bool = False
    independently_enforced_risk_veto: bool = False
    real_market_data_authenticated: bool = False
    unbypassable_global_entry: bool = False
    broker_orders_transmitted: int = 0
    live_trading_enabled: bool = False
    production_ready: bool = False


def _id(value: object, kind: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise Stage55SyntheticBookBlocked(f"{kind} is not a bounded ASCII identifier")
    return value


def _amount(value: object, kind: str, *, allow_zero: bool = False) -> int:
    if (type(value) is not int or value < (0 if allow_zero else 1)
            or value > _MAX_CENTS):
        raise Stage55SyntheticBookBlocked(f"{kind} must be a bounded integer-cent amount")
    return value


def _quantity(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 1_000_000:
        raise Stage55SyntheticBookBlocked("Quantity must be an explicit bounded positive integer")
    return value


def _hash_event(row: tuple) -> str:
    body = json.dumps(["STAGE55_EVENT_V1", *row], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class Stage55IsolatedSyntheticExecutionBook:
    """Local atomic intent/hold/fill/cancel in ONE SQLite file; research only."""

    def __init__(
        self, *, db_path: Path, account_id: str, starting_cents: int,
        policy: Stage55SyntheticPolicy = Stage55SyntheticPolicy(),
        excluded_ledger_paths: tuple[Path, ...] = (),
        fo_boundary: SyntheticFORiskBoundary | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not isinstance(db_path, Path):
            raise TypeError("Explicit SQLite Path required")
        if not isinstance(policy, Stage55SyntheticPolicy):
            raise TypeError("Stage55SyntheticPolicy required")
        if not isinstance(excluded_ledger_paths, tuple):
            raise TypeError("Excluded ledger paths must be a tuple")
        if fo_boundary is not None and not isinstance(fo_boundary, SyntheticFORiskBoundary):
            raise TypeError("Typed F&O risk boundary required")
        if not callable(clock):
            raise TypeError("Explicit synthetic clock must be callable")
        self.account_id = _id(account_id, "Account ID")
        self.starting_cents = _amount(starting_cents, "Starting cents")
        self.policy = policy
        self._path = db_path
        self._fo_boundary = fo_boundary
        self._clock = clock
        if fo_boundary is not None and (
            any(p.account_id != self.account_id or p.virtual_capital_cents != self.starting_cents
                for p in fo_boundary.packets)
            or policy.max_single_reserve_bps > fo_boundary.policy.max_single_debit_bps
            or policy.max_open_reserve_bps > fo_boundary.policy.max_portfolio_debit_bps
        ):
            raise Stage55SyntheticBookBlocked("F&O risk boundary account/capital/policy mismatch")
        try:
            if not db_path.name or db_path.is_dir() or any(
                p.is_symlink() for p in (db_path, *db_path.parents)
            ):
                raise Stage55SyntheticBookBlocked("Synthetic execution SQLite path is unsafe")
            canonical = db_path.resolve()
            self._path = canonical
            self._file_identity = self._identity() if canonical.exists() else None
            for other in excluded_ledger_paths:
                if not isinstance(other, Path):
                    raise TypeError("Excluded ledger paths must be Paths")
                if other.resolve() == canonical:
                    raise Stage55SyntheticBookBlocked("Cannot reuse an existing ledger DB path")
            self._scope = hashlib.sha256(json.dumps(
                ["STAGE55_SINGLE_DB_ONLY_V1", self.account_id, self.starting_cents,
                 policy.max_single_reserve_bps, policy.max_open_reserve_bps,
                 str(canonical),
                 *([] if fo_boundary is None else ["MANDATORY_FO_V1", fo_boundary.digest])],
                separators=(",", ":"), ensure_ascii=False,
            ).encode("utf-8")).hexdigest()
            db_path.parent.mkdir(parents=True, exist_ok=True)
            with self._conn(create=True) as conn:
                conn.execute("""CREATE TABLE IF NOT EXISTS execution_head(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    account_id TEXT NOT NULL, starting_cents INTEGER NOT NULL,
                    scope_sha TEXT NOT NULL, cash_cents INTEGER NOT NULL,
                    reserved_cents INTEGER NOT NULL, revision INTEGER NOT NULL,
                    event_sha TEXT NOT NULL
                )""")
                conn.execute("""CREATE TABLE IF NOT EXISTS execution_events(
                    seq INTEGER PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE,
                    kind TEXT NOT NULL CHECK(kind IN ('OPEN','FILL','CANCEL','CLOSE')),
                    order_id TEXT NOT NULL, symbol TEXT NOT NULL, qty INTEGER NOT NULL,
                    price_cents INTEGER NOT NULL, fee_cents INTEGER NOT NULL,
                    fee_buffer_cents INTEGER NOT NULL,
                    previous_sha TEXT NOT NULL, event_sha TEXT NOT NULL
                )""")
                conn.execute("""CREATE TABLE IF NOT EXISTS execution_local_risk(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    scope_sha TEXT NOT NULL, stopped INTEGER NOT NULL
                    CHECK(stopped IN (0,1)), risk_revision INTEGER NOT NULL
                )""")
                conn.execute("""CREATE TABLE IF NOT EXISTS execution_fo_boundary(
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    scope_sha TEXT NOT NULL, boundary_sha TEXT NOT NULL
                )""")
                conn.execute("""CREATE TABLE IF NOT EXISTS execution_fo_permits(
                    seq INTEGER PRIMARY KEY, permit_json TEXT NOT NULL
                )""")
                conn.execute("BEGIN IMMEDIATE")
                head = conn.execute("SELECT 1 FROM execution_head WHERE singleton=1").fetchone()
                if head is None:
                    if conn.execute("SELECT 1 FROM execution_events LIMIT 1").fetchone():
                        raise Stage55SyntheticBookBlocked("Missing head with existing history")
                    conn.execute(
                        "INSERT INTO execution_head VALUES (1,?,?,?,?,?,?,?)",
                        (self.account_id, self.starting_cents, self._scope,
                         self.starting_cents, 0, 0, _GENESIS),
                    )
                    if fo_boundary is not None:
                        conn.execute("INSERT INTO execution_fo_boundary VALUES (1,?,?)",
                                     (self._scope, fo_boundary.digest))
                risk = conn.execute(
                    "SELECT scope_sha, stopped, risk_revision FROM execution_local_risk WHERE singleton=1"
                ).fetchone()
                if risk is None:
                    # A previously initialized signed scope must never silently
                    # reset a missing stop record, even before its first order.
                    if fo_boundary is not None and head is not None:
                        raise Stage55SyntheticBookBlocked(
                            "Existing signed book lacks local risk state; manual recovery required"
                        )
                    previous = conn.execute("SELECT revision FROM execution_head WHERE singleton=1").fetchone()
                    if previous is None or previous[0] != 0:
                        raise Stage55SyntheticBookBlocked(
                            "Existing nonempty book lacks local risk state; manual migration required"
                        )
                    conn.execute(
                        "INSERT INTO execution_local_risk VALUES (1, ?, 0, 0)", (self._scope,)
                    )
                else:
                    if (risk[0] != self._scope or type(risk[1]) is not int
                            or risk[1] not in (0, 1)
                            or type(risk[2]) is not int or not 0 <= risk[2] <= 100000):
                        raise Stage55SyntheticBookBlocked("Local synthetic risk state invalid")
                self._replay_checked(conn)
                self._upgrade_close_schema(conn)
                self._verify_file_identity()
                conn.commit()
        except Stage55SyntheticBookBlocked:
            raise
        except (SyntheticFORiskBlocked, OSError, sqlite3.Error, OverflowError, ValueError) as exc:
            raise Stage55SyntheticBookBlocked("Synthetic execution book initialization failed") from exc

    def _upgrade_close_schema(self, conn):
        """Verified selected v1 books migrate in this SAME rollback-safe transaction."""
        schema=conn.execute("SELECT sql FROM sqlite_master WHERE name='execution_events'").fetchone()
        if self._fo_boundary is None or "'CLOSE'" in schema[0]:
            return
        columns=tuple(row[1] for row in conn.execute('PRAGMA table_info(execution_events)'))
        expected=('seq','operation_id','kind','order_id','symbol','qty','price_cents',
                  'fee_cents','fee_buffer_cents','previous_sha','event_sha')
        custom=conn.execute("SELECT name FROM sqlite_master WHERE tbl_name='execution_events' AND type IN ('index','trigger') AND sql IS NOT NULL").fetchall()
        if columns!=expected or custom:
            raise Stage55SyntheticBookBlocked('Custom execution schema requires explicit reviewed migration')
        conn.execute("""CREATE TABLE execution_events_stage89(
            seq INTEGER PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL CHECK(kind IN ('OPEN','FILL','CANCEL','CLOSE')),
            order_id TEXT NOT NULL, symbol TEXT NOT NULL, qty INTEGER NOT NULL,
            price_cents INTEGER NOT NULL, fee_cents INTEGER NOT NULL,
            fee_buffer_cents INTEGER NOT NULL, previous_sha TEXT NOT NULL, event_sha TEXT NOT NULL
        )""")
        conn.execute('INSERT INTO execution_events_stage89 SELECT * FROM execution_events')
        conn.execute('DROP TABLE execution_events')
        conn.execute('ALTER TABLE execution_events_stage89 RENAME TO execution_events')
        self._replay_checked(conn)

    def _identity(self):
        # Local replacement detection only; not a durable external rollback anchor.
        try:
            if (any(p.is_symlink() for p in (self._path, *self._path.parents))
                    or not self._path.is_file()):
                raise Stage55SyntheticBookBlocked("Synthetic DB path changed or missing")
            stat = self._path.stat()
            if stat.st_nlink != 1:
                raise Stage55SyntheticBookBlocked("Hardlink alias of synthetic DB is unsupported")
            return stat.st_dev, stat.st_ino
        except Stage55SyntheticBookBlocked:
            raise
        except OSError as exc:
            raise Stage55SyntheticBookBlocked("Synthetic DB identity unavailable") from exc

    def _verify_file_identity(self):
        if self._identity() != self._file_identity:
            raise Stage55SyntheticBookBlocked("Synthetic DB identity changed; manual recovery required")

    @contextmanager
    def _conn(self, *, create=False, read_only=False):
        if self._file_identity is not None:
            self._verify_file_identity()
            mode = "ro" if read_only else "rw"
        elif create and not read_only:
            if (any(p.is_symlink() for p in (self._path, *self._path.parents))
                    or not self._path.parent.is_dir()):
                raise Stage55SyntheticBookBlocked("Synthetic DB path changed or missing")
            mode = "rwc"
        else:
            raise Stage55SyntheticBookBlocked("Synthetic DB identity not initialized")
        conn = sqlite3.connect(self._path.as_uri()+"?mode="+mode, uri=True,
                               timeout=5, isolation_level=None)
        try:
            if self._file_identity is None:
                self._file_identity = self._identity()
            self._verify_file_identity()
            conn.execute("PRAGMA busy_timeout=5000")
            if read_only:
                conn.execute("PRAGMA query_only=ON")
            else:
                conn.execute("PRAGMA journal_mode=WAL")
            yield conn
        finally:
            # A noncommitted BEGIN IMMEDIATE rolls back when closed.
            conn.close()

    def _replay_checked(self, conn):
        head = conn.execute(
            "SELECT account_id,starting_cents,scope_sha,cash_cents,reserved_cents,"
            "revision,event_sha FROM execution_head WHERE singleton=1"
        ).fetchone()
        if head is None or tuple(head[:3]) != (
            self.account_id, self.starting_cents, self._scope,
        ):
            raise Stage55SyntheticBookBlocked("Synthetic book scope/head changed")
        try:
            derived = self._derive(conn)
        except SyntheticFORiskBlocked as exc:
            raise Stage55SyntheticBookBlocked('Malformed synthetic position/risk history') from exc
        if (head[3] != derived[1] or head[4] != derived[2]
                or head[5] != derived[5] or head[6] != derived[6]):
            raise Stage55SyntheticBookBlocked("Synthetic event/head balances disagree")
        self._check_fo_history(conn, derived[0])
        return derived

    @staticmethod
    def _read_risk_proof(conn, seq):
        # Check byte length inside SQLite before returning the proof to Python.
        row = conn.execute(
            "SELECT CASE WHEN typeof(permit_json)='text' "
            "AND length(CAST(permit_json AS BLOB)) BETWEEN 1 AND 16384 "
            "THEN permit_json ELSE NULL END FROM execution_fo_permits WHERE seq=?",
            (seq,),
        ).fetchone()
        if row is None:
            raise Stage55SyntheticBookBlocked("Missing persisted synthetic risk proof")
        if row[0] is None:
            raise Stage55SyntheticBookBlocked("Invalid persisted synthetic risk proof size or type")
        return row[0]

    def _check_fo_history(self, conn, orders):
        marker = conn.execute("SELECT scope_sha,boundary_sha FROM execution_fo_boundary WHERE singleton=1").fetchone()
        # Do not materialize an oversized or non-text proof from a damaged DB.
        proof_rows = conn.execute(
            "SELECT seq, CASE WHEN typeof(permit_json)='text' AND length(CAST(permit_json AS BLOB)) BETWEEN 1 AND 16384 "
            "THEN permit_json ELSE NULL END FROM execution_fo_permits LIMIT ?", (_MAX_EVENTS+1,)
        ).fetchall()
        if len(proof_rows) > _MAX_EVENTS:
            raise Stage55SyntheticBookBlocked("Bounded synthetic risk journal capacity exceeded")
        if any(raw is None for _, raw in proof_rows):
            raise Stage55SyntheticBookBlocked("Invalid persisted synthetic risk proof size or type")
        proofs = dict(proof_rows)
        boundary = self._fo_boundary
        if boundary is None:
            if marker is not None or proofs:
                raise Stage55SyntheticBookBlocked("Mandatory F&O boundary cannot be omitted")
            return
        boundary_digest = boundary.digest
        if marker != (self._scope, boundary_digest):
            raise Stage55SyntheticBookBlocked("Mandatory F&O boundary missing or changed")
        # Selected F&O stop is one-way: only STOP increments the revision;
        # the legacy rearm API is forbidden. Reject impossible persisted pairs.
        risk = conn.execute(
            "SELECT scope_sha, stopped, risk_revision FROM execution_local_risk WHERE singleton=1"
        ).fetchone()
        if (risk is None or risk[0] != self._scope
                or type(risk[1]) is not int or risk[1] not in (0, 1)
                or type(risk[2]) is not int or not 0 <= risk[2] <= 100000
                or bool(risk[1]) != (risk[2] > 0)):
            raise Stage55SyntheticBookBlocked("Selected F&O one-way risk state inconsistent")
        current_risk_revision = risk[2]
        rows = conn.execute("SELECT seq,operation_id,kind,order_id,symbol,qty,price_cents,fee_cents,fee_buffer_cents,previous_sha FROM execution_events WHERE kind!='CANCEL' ORDER BY seq LIMIT ?", (_MAX_EVENTS+1,)).fetchall()
        if set(proofs) != {r[0] for r in rows}:
            raise Stage55SyntheticBookBlocked("Synthetic F&O risk journal coverage mismatch")
        order_symbols = {k: v["symbol"] for k, v in orders.items()}
        # Journal order and signed evidence time must agree across contracts.
        # A clock rollback must not make an earlier fill/quote appear current.
        last_issued_epoch = 0
        last_risk_revision = 0
        try:
            for seq, op, kind, oid, sym, qty, price, fee, buffer, prev in rows:
                if kind=='CLOSE':
                    authorization=SyntheticCloseAuthorization.decode(proofs[seq])
                    contract=boundary.position_contract(sym)
                    request=SyntheticCloseRequest(op,oid,sym,contract['contract_sha256'],qty,price,fee)
                    verify_close_authorization(boundary,authorization,request,
                        scope=self._scope,revision=seq-1,tip=prev,
                        risk_revision=authorization.risk_revision,now_epoch=authorization.issued_epoch)
                    if authorization.issued_epoch < last_issued_epoch:
                        raise Stage55SyntheticBookBlocked("Synthetic signed event chronology regressed")
                    last_issued_epoch = authorization.issued_epoch
                    if not last_risk_revision <= authorization.risk_revision <= current_risk_revision:
                        raise Stage55SyntheticBookBlocked("Synthetic signed close risk revision inconsistent")
                    last_risk_revision = authorization.risk_revision
                    continue
                permit = SyntheticFORiskPermit.decode(proofs[seq])
                operation = SyntheticFOOperation(kind, op, oid, sym, qty, price, fee, buffer)
                boundary._verify_for_digest(permit, operation, boundary_digest=boundary_digest, scope=self._scope, revision=seq-1,
                                tip=prev, risk_revision=permit.risk_revision, now_epoch=permit.issued_epoch)
                boundary.review(operation, permit.telemetry, permit.issued_epoch, False, order_symbols)
                # OPEN/FILL can only precede the first stop in this protected
                # scope. Signed evidence cannot authorize a post-stop entry.
                if permit.risk_revision != 0 or last_risk_revision != 0:
                    raise Stage55SyntheticBookBlocked("Synthetic entry risk revision inconsistent with one-way stop")
                if permit.issued_epoch < last_issued_epoch:
                    raise Stage55SyntheticBookBlocked("Synthetic signed event chronology regressed")
                last_issued_epoch = permit.issued_epoch
        except (SyntheticFORiskBlocked, ValueError, TypeError) as exc:
            raise Stage55SyntheticBookBlocked("Synthetic F&O risk journal verification failed") from exc

    def _derive(self, conn):
        events = conn.execute(
            "SELECT seq,operation_id,kind,order_id,symbol,qty,price_cents,"
            "fee_cents,fee_buffer_cents,previous_sha,event_sha "
            "FROM execution_events ORDER BY seq LIMIT ?", (_MAX_EVENTS+1,)
        ).fetchall()
        if len(events) > _MAX_EVENTS:
            raise Stage55SyntheticBookBlocked("Bounded synthetic journal capacity exceeded")
        cash = self.starting_cents
        reserved = 0
        paid_notional = paid_fees = 0
        exit_proceeds = 0
        previous = _GENESIS
        orders = {}
        operation_ids = set()
        for expected_seq, event in enumerate(events, start=1):
            seq, op, kind, oid, sym, qty, price, fee, buffer, prev, hashed = event
            core = event[:-1]
            if (seq != expected_seq or _ID.fullmatch(op or "") is None
                    or _ID.fullmatch(oid or "") is None or op in operation_ids
                    or prev != previous or hashed != _hash_event(core)):
                raise Stage55SyntheticBookBlocked("Synthetic journal sequence or hash altered")
            operation_ids.add(op)
            # Replay the same journal-derived risk veto that guards new
            # mutations, using only the state preceding this event. A valid
            # permit and balanced ledger do not override realized losses.
            # Cancellation and authorized risk-reducing closes remain allowed.
            if self._fo_boundary is not None and kind in ("OPEN", "FILL"):
                reasons = _realized_veto_reasons(
                    _realized_risk(orders, self.starting_cents), self._fo_boundary.policy,
                )
                if reasons:
                    raise Stage55SyntheticBookBlocked(reasons[0])
            if kind == "OPEN":
                if (op != oid or oid in orders
                        or _SYMBOL.fullmatch(sym or "") is None
                        or not 1 <= qty <= 1_000_000 or not 1 <= price <= _MAX_CENTS
                        or not 0 <= buffer <= _MAX_CENTS or fee != 0):
                    raise Stage55SyntheticBookBlocked("Invalid synthetic opening event")
                held = qty * price + buffer
                if (held > _MAX_CENTS or held > cash - reserved
                        or held * 10000 > self.starting_cents * self.policy.max_single_reserve_bps
                        or (reserved + held) * 10000 >
                            self.starting_cents * self.policy.max_open_reserve_bps):
                    raise Stage55SyntheticBookBlocked("Synthetic opening exceeded budget policy")
                orders[oid] = dict(
                    symbol=sym, qty=qty, filled=0, limit=price,
                    fee_budget=buffer, fee_spent=0, state="PENDING_SYNTHETIC",
                    paid_notional=0,
                    closed=0, open_premium=0, open_fees=0, exit_fees=0,
                    exit_proceeds=0, realized_gross=0, realized_net=0,
                    last_fill_epoch=0, closes=[], realized_steps=[],
                )
                reserved += held
            elif kind == "FILL":
                order = orders.get(oid)
                if (order is None or sym != "" or buffer != 0
                        or order["state"] not in ("PENDING_SYNTHETIC", "PARTIAL_SYNTHETIC")
                        or not 1 <= qty <= order["qty"] - order["filled"]
                        or not 1 <= price <= order["limit"]
                        or not 0 <= fee <= order["fee_budget"] - order["fee_spent"]):
                    raise Stage55SyntheticBookBlocked("Invalid synthetic fill event")
                paid = qty * price + fee
                # The price difference (limit - fill) becomes available.
                cash -= paid
                reserved -= qty * order["limit"] + fee
                order["filled"] += qty
                order["fee_spent"] += fee
                order["paid_notional"] += qty * price
                order['open_premium'] += qty*price
                order['open_fees'] += fee
                if self._fo_boundary is not None:
                    proof=self._read_risk_proof(conn,seq)
                    order['last_fill_epoch']=SyntheticFORiskPermit.decode(proof).issued_epoch
                if order["filled"] == order["qty"]:
                    reserved -= order["fee_budget"] - order["fee_spent"]
                    order["state"] = "FILLED_SYNTHETIC"
                else:
                    order["state"] = "PARTIAL_SYNTHETIC"
                paid_notional += qty * price
                paid_fees += fee
            elif kind == "CANCEL":
                order = orders.get(oid)
                if (order is None or sym != "" or qty != 0 or price != 0
                        or fee != 0 or buffer != 0
                        or order["state"] not in ("PENDING_SYNTHETIC", "PARTIAL_SYNTHETIC")):
                    raise Stage55SyntheticBookBlocked("Invalid synthetic cancellation event")
                remaining = order["qty"] - order["filled"]
                reserved -= remaining * order["limit"] + (
                    order["fee_budget"] - order["fee_spent"]
                )
                order["state"] = "CANCELLED_SYNTHETIC"
            elif kind=='CLOSE':
                if self._fo_boundary is None or buffer!=0:
                    raise Stage55SyntheticBookBlocked('Close requires the selected F&O boundary')
                order=orders.get(oid)
                if order is None:
                    raise Stage55SyntheticBookBlocked('No existing long position')
                contract=self._fo_boundary.position_contract(sym)
                request=SyntheticCloseRequest(op,oid,sym,contract['contract_sha256'],qty,price,fee)
                positions=[self._order_snapshot(k,o) for k,o in orders.items()]
                validate_close_position(self._fo_boundary,request,positions)
                proof=self._read_risk_proof(conn,seq)
                authorization=SyntheticCloseAuthorization.decode(proof)
                if authorization.quote.observed_epoch<order['last_fill_epoch']:
                    raise Stage55SyntheticBookBlocked('Close quote predates position fill')
                held_qty=order['filled']-order['closed']
                allocated,entry_fee=allocate_entry_costs(order['open_premium'],order['open_fees'],held_qty,qty)
                proceeds=qty*price
                if fee>proceeds:
                    raise Stage55SyntheticBookBlocked('Exit fee exceeds proceeds')
                order['open_premium']-=allocated
                order['open_fees']-=entry_fee
                order['closed']+=qty
                order['exit_fees']+=fee
                order['exit_proceeds']+=proceeds
                gross=proceeds-allocated
                net=gross-entry_fee-fee
                order['realized_gross']+=gross
                order['realized_net']+=net
                complete = order['realized_net'] if order['closed'] == order['filled'] else None
                order['realized_steps'].append((seq, net, complete))
                order['closes'].append(SyntheticCloseAccounting(op,oid,qty,allocated,entry_fee,
                    proceeds,fee,gross,net,held_qty-qty,order['open_premium'],order['open_fees']))
                cash+=proceeds-fee
                exit_proceeds+=proceeds
                paid_fees+=fee
            else:
                raise Stage55SyntheticBookBlocked("Unsupported synthetic event kind")
            if (cash < 0 or reserved < 0 or reserved > cash or cash > _MAX_CENTS
                    or paid_notional + paid_fees + cash != self.starting_cents+exit_proceeds
                    or cash+sum(o['open_premium']+o['open_fees'] for o in orders.values())
                       != self.starting_cents+sum(o['realized_net'] for o in orders.values())):
                raise Stage55SyntheticBookBlocked("Synthetic cash conservation failed")
            self._check_fo_capital(orders, cash, reserved)
            previous = hashed
        recomputed = sum(
            (o["qty"] - o["filled"]) * o["limit"]
            + o["fee_budget"] - o["fee_spent"]
            for o in orders.values()
            if o["state"] in ("PENDING_SYNTHETIC", "PARTIAL_SYNTHETIC")
        )
        if recomputed != reserved:
            raise Stage55SyntheticBookBlocked("Synthetic open-order reserves disagree")
        return orders, cash, reserved, paid_notional, paid_fees, len(events), previous

    def selected_fo_debit_limits(self) -> tuple[int, int]:
        """Gross lifetime entry limits in cents, for the portfolio and each underlying."""
        if self._fo_boundary is None:
            raise Stage55SyntheticBookBlocked("Selected F&O boundary required")
        policy = self._fo_boundary.policy
        return (self.starting_cents * policy.max_portfolio_debit_bps // 10000,
                self.starting_cents * policy.max_per_underlying_debit_bps // 10000)

    def _check_fo_capital(self, orders, cash, reserved):
        """Selected account's gross paid premium + fees + open holds, under lock."""
        boundary = self._fo_boundary
        if boundary is None:
            return
        # Closing proceeds never replenish the originally reviewed allocation.
        committed = sum(o['paid_notional']+o['fee_spent'] for o in orders.values())+reserved
        portfolio_limit, underlying_limit = self.selected_fo_debit_limits()
        if committed > portfolio_limit:
            raise Stage55SyntheticBookBlocked("Selected F&O account committed-capital limit exceeded")
        markets = {}
        for spec in boundary.instruments:
            units = debit = 0
            for order in orders.values():
                if order['symbol'] != spec.symbol:
                    continue
                pending = order['state'] in ('PENDING_SYNTHETIC', 'PARTIAL_SYNTHETIC')
                remaining = order['qty'] - order['filled'] if pending else 0
                units += order['filled'] + remaining
                debit += order['paid_notional'] + order['fee_spent']
                if pending:
                    debit += remaining * order['limit'] + order['fee_budget'] - order['fee_spent']
            # A signed research packet is a bounded allocation, not an endless
            # permission to reopen its full lot after each fill or partial cancel.
            if units > spec.quantity:
                raise Stage55SyntheticBookBlocked("Selected research allocation already committed")
            markets[spec.underlying] = markets.get(spec.underlying, 0) + debit
        if any(debit > underlying_limit for debit in markets.values()):
            raise Stage55SyntheticBookBlocked("Selected F&O underlying committed-capital limit exceeded")

    def _validated_clock_epoch(self) -> int:
        """Accept ordinary numeric wall clocks, never coercible text or bool."""
        try:
            value = self._clock()
            if (type(value) not in (int, float) or not 1 <= value <= 10**12
                    or not math.isfinite(value)):
                raise ValueError("Invalid clock value")
            return int(value)
        except Exception as exc:
            raise Stage55SyntheticBookBlocked("Trusted synthetic clock unavailable") from exc

    def _write_event(self, conn, core: tuple, hashed: str) -> None:
        """Patchable test seam to simulate a crash before commit."""
        conn.execute("INSERT INTO execution_events VALUES (?,?,?,?,?,?,?,?,?,?,?)", (*core, hashed))

    def _record(self, *, operation_id: str, kind: str, order_id: str,
                symbol: str = "", qty: int = 0, price: int = 0,
                fee: int = 0, buffer: int = 0,
                expected_revision: int | None = None,
                expected_journal_tip: str | None = None,
                risk_permit: SyntheticFORiskPermit | None = None,
                close_request: SyntheticCloseRequest | None = None,
                close_authorization: SyntheticCloseAuthorization | None = None) -> Stage55SyntheticReceipt:
        op = _id(operation_id, "Operation ID")
        oid = _id(order_id, "Order ID")
        if (expected_revision is None) != (expected_journal_tip is None):
            raise Stage55SyntheticBookBlocked("Revision and journal head must be supplied together")
        if expected_revision is not None and (
            type(expected_revision) is not int or expected_revision < 0
            or not isinstance(expected_journal_tip, str)
            or _SHA256.fullmatch(expected_journal_tip) is None
        ):
            raise Stage55SyntheticBookBlocked("Invalid expected synthetic SQLite version")
        try:
            with self._conn() as conn:
                conn.execute("BEGIN IMMEDIATE")
                orders, cash, held, _, _, rev, previous = self._replay_checked(conn)
                risk_row = conn.execute(
                    "SELECT scope_sha, stopped, risk_revision FROM execution_local_risk WHERE singleton=1"
                ).fetchone()
                if (risk_row is None or risk_row[0] != self._scope
                        or type(risk_row[1]) is not int or risk_row[1] not in (0, 1)
                        or type(risk_row[2]) is not int or not 0 <= risk_row[2] <= 100000):
                    raise Stage55SyntheticBookBlocked("Local kill-switch state missing or invalid")
                if kind=='CLOSE':
                    if (self._fo_boundary is None or not isinstance(close_request,SyntheticCloseRequest)
                            or not isinstance(close_authorization,SyntheticCloseAuthorization)
                            or (close_request.operation_id,close_request.order_id,close_request.symbol,
                                close_request.quantity,close_request.price_cents,close_request.fee_cents)
                               !=(op,oid,symbol,qty,price,fee) or buffer!=0
                            or close_request.contract_sha256!=self._fo_boundary.position_contract(symbol)['contract_sha256']):
                        raise Stage55SyntheticBookBlocked('Authenticated exact-contract close request required')
                # Compare a previously observed head WITHIN the same
                # BEGIN IMMEDIATE transaction that makes the mutation.
                # This is only one SQLite file; direct legacy writes can
                # still omit this optional, cooperative check.
                if expected_revision is not None and (
                    expected_revision != rev or expected_journal_tip != previous
                ):
                    raise Stage55SyntheticBookBlocked("Stale synthetic SQLite snapshot denied")
                existing_event = conn.execute(
                    "SELECT kind,order_id,symbol,qty,price_cents,fee_cents,fee_buffer_cents "
                    "FROM execution_events WHERE operation_id=?", (op,),
                ).fetchone()
                if existing_event is not None and self._fo_boundary is not None:
                    if existing_event != (kind, oid, symbol, qty, price, fee, buffer):
                        raise Stage55SyntheticBookBlocked("Idempotency ID conflicts with committed operation")
                    if kind=='CLOSE':
                        seq,old_tip=conn.execute('SELECT seq,previous_sha FROM execution_events WHERE operation_id=?',(op,)).fetchone()
                        stored=self._read_risk_proof(conn,seq)
                        if close_authorization.encode()!=stored:
                            raise Stage55SyntheticBookBlocked('Exact authenticated committed close retry required')
                        verify_close_authorization(self._fo_boundary,close_authorization,close_request,
                            scope=self._scope,revision=seq-1,tip=old_tip,
                            risk_revision=close_authorization.risk_revision,now_epoch=close_authorization.issued_epoch)
                    state = orders[oid]
                    self._verify_file_identity()
                    # Read-only acknowledgement, including after lost response /
                    # restart. It grants no new permit and changes no journal row.
                    return Stage55SyntheticReceipt(
                        account_id=self.account_id, operation_id=op, order_id=oid,
                        event_kind=kind, order_state=state['state'],
                        filled_quantity=state['filled'], cash_cents=cash,
                        open_reserved_cents=held, available_cents=cash-held,
                        revision=rev, journal_tip=previous, replayed=True,
                        close_accounting=next((c for c in state['closes'] if c.operation_id==op),None),
                        position_state=self._position_state(state),
                    )
                if existing_event is not None:
                    raise Stage55SyntheticBookBlocked("Repeated operation ID denied")
                # Exact committed retries above only acknowledge durable history.
                # Every NEW risk-increasing mutation must still pass the stop
                # and realized-risk checks under this same SQLite write lock.
                if kind in ("OPEN", "FILL") and deployment_paper_entries_blocked():
                    raise Stage55SyntheticBookBlocked(GLOBAL_PAPER_CUTOVER_NOT_VERIFIED)
                if risk_row[1] and kind not in ("CANCEL","CLOSE"):
                    raise Stage55SyntheticBookBlocked("Local synthetic kill switch stops reserve and fill")
                if self._fo_boundary is not None and kind in ('OPEN','FILL'):
                    realized = _realized_risk(orders, self.starting_cents)
                    reasons = _realized_veto_reasons(realized, self._fo_boundary.policy)
                    if reasons:
                        raise Stage55SyntheticBookBlocked(reasons[0])
                if rev >= _MAX_EVENTS:
                    raise Stage55SyntheticBookBlocked("Synthetic journal capacity reached")
                if kind=='CLOSE':
                    now=self._validated_clock_epoch()
                    verify_close_authorization(self._fo_boundary,close_authorization,close_request,
                        scope=self._scope,revision=rev,tip=previous,risk_revision=risk_row[2],now_epoch=now)
                    position=validate_close_position(self._fo_boundary,close_request,
                        [self._order_snapshot(k,o) for k,o in orders.items()])
                    if close_authorization.quote.observed_epoch<position.last_fill_epoch:
                        raise Stage55SyntheticBookBlocked('Close quote predates position fill')
                elif self._fo_boundary is not None and kind != "CANCEL":
                    operation = SyntheticFOOperation(kind, op, oid, symbol, qty, price, fee, buffer)
                    now = self._validated_clock_epoch()
                    self._fo_boundary.verify(
                        risk_permit, operation, scope=self._scope, revision=rev,
                        tip=previous, risk_revision=risk_row[2], now_epoch=now,
                    )
                    self._fo_boundary.review(
                        operation, risk_permit.telemetry, now, bool(risk_row[1]),
                        {k: v['symbol'] for k, v in orders.items()},
                    )
                if kind == "OPEN":
                    if oid in orders or op != oid:
                        raise Stage55SyntheticBookBlocked("Duplicate synthetic order ID denied")
                    budget = qty * price + buffer
                    if (budget > cash - held or
                            budget * 10000 > self.starting_cents *
                                self.policy.max_single_reserve_bps or
                            (held + budget) * 10000 > self.starting_cents *
                                self.policy.max_open_reserve_bps):
                        raise Stage55SyntheticBookBlocked("Synthetic reserve or risk cap exceeded")
                    trial = dict(orders)
                    trial[oid] = dict(symbol=symbol, qty=qty, filled=0, limit=price,
                                      fee_budget=buffer, fee_spent=0, paid_notional=0,
                                      state='PENDING_SYNTHETIC')
                    self._check_fo_capital(trial, cash, held+budget)
                elif kind!='CLOSE':
                    existing = orders.get(oid)
                    if existing is None or existing["state"] not in (
                        "PENDING_SYNTHETIC", "PARTIAL_SYNTHETIC"
                    ):
                        raise Stage55SyntheticBookBlocked("No open synthetic order to update")
                    if kind == "FILL":
                        if qty > existing["qty"] - existing["filled"] or (
                            price > existing["limit"] or
                            fee > existing["fee_budget"] - existing["fee_spent"]
                        ):
                            raise Stage55SyntheticBookBlocked("Synthetic fill exceeds remaining limits")
                    elif kind != "CANCEL":
                        raise Stage55SyntheticBookBlocked("Unknown synthetic operation")
                core = (rev + 1, op, kind, oid, symbol, qty, price, fee, buffer, previous)
                new_hash = _hash_event(core)
                self._write_event(conn, core, new_hash)
                if self._fo_boundary is not None and kind != "CANCEL":
                    conn.execute("INSERT INTO execution_fo_permits VALUES (?,?)",
                                 (rev+1, close_authorization.encode() if kind=='CLOSE' else risk_permit.encode()))
                # Derive all balances in this SAME transaction from the
                # immutable event history. The head is the second committed
                # half of the same SQLite transaction, not another DB.
                calculated = self._derive(conn)
                updated = conn.execute(
                    "UPDATE execution_head SET cash_cents=?,reserved_cents=?,"
                    "revision=?,event_sha=? WHERE singleton=1 AND revision=? AND event_sha=?",
                    (calculated[1], calculated[2], rev + 1, new_hash, rev, previous),
                ).rowcount
                if updated != 1:
                    raise Stage55SyntheticBookBlocked("Synthetic head compare-and-swap failed")
                checked = self._replay_checked(conn)
                if checked[5] != rev + 1 or checked[6] != new_hash:
                    raise Stage55SyntheticBookBlocked("Post-event verification failed")
                state = checked[0][oid]
                self._verify_file_identity()
                conn.commit()
                return Stage55SyntheticReceipt(
                    account_id=self.account_id, operation_id=op,
                    order_id=oid, event_kind=kind,
                    order_state=state["state"], filled_quantity=state["filled"],
                    cash_cents=checked[1], open_reserved_cents=checked[2],
                    available_cents=checked[1] - checked[2],
                    revision=checked[5], journal_tip=checked[6],
                    close_accounting=next((c for c in state['closes'] if c.operation_id==op),None),
                    position_state=self._position_state(state),
                )
        except Stage55SyntheticBookBlocked:
            raise
        except SyntheticFORiskBlocked as exc:
            raise Stage55SyntheticBookBlocked("Mandatory synthetic F&O risk veto: " + str(exc)) from exc
        except (OSError, sqlite3.Error, OverflowError, TypeError, ValueError) as exc:
            raise Stage55SyntheticBookBlocked("Local synthetic transaction failed") from exc

    def reserve_synthetic_buy(self, *, request_id: str, symbol: str,
                              quantity: int, limit_price_cents: int,
                              fee_buffer_cents: int,
                              expected_revision: int | None = None,
                              expected_journal_tip: str | None = None,
                              risk_permit: SyntheticFORiskPermit | None = None) -> Stage55SyntheticReceipt:
        if not isinstance(symbol, str) or _SYMBOL.fullmatch(symbol) is None:
            raise Stage55SyntheticBookBlocked("Only bounded uppercase synthetic equity symbols supported")
        qty = _quantity(quantity)
        price = _amount(limit_price_cents, "Synthetic limit price")
        buffer = _amount(fee_buffer_cents, "Synthetic fee buffer", allow_zero=True)
        if qty * price + buffer > _MAX_CENTS:
            raise Stage55SyntheticBookBlocked("Synthetic order exceeds bounded monetary amount")
        return self._record(
            operation_id=request_id, kind="OPEN", order_id=request_id,
            symbol=symbol, qty=qty, price=price, buffer=buffer,
            expected_revision=expected_revision,
            expected_journal_tip=expected_journal_tip,
            risk_permit=risk_permit,
        )

    def record_simulated_fill(self, *, order_id: str, fill_id: str,
                              quantity: int, price_cents: int,
                              fee_cents: int, evidence_source: str,
                              expected_revision: int | None = None,
                              expected_journal_tip: str | None = None,
                              risk_permit: SyntheticFORiskPermit | None = None) -> Stage55SyntheticReceipt:
        if evidence_source != "LOCAL_SYNTHETIC_TEST_ONLY":
            raise Stage55SyntheticBookBlocked("Only explicitly synthetic local fills can be recorded")
        return self._record(
            operation_id=fill_id, kind="FILL", order_id=order_id,
            qty=_quantity(quantity),
            price=_amount(price_cents, "Synthetic fill price"),
            fee=_amount(fee_cents, "Synthetic fees", allow_zero=True),
            expected_revision=expected_revision,
            expected_journal_tip=expected_journal_tip,
            risk_permit=risk_permit,
        )

    def cancel_unfilled(self, *, order_id: str, cancel_id: str,
                        evidence_source: str,
                        expected_revision: int | None = None,
                        expected_journal_tip: str | None = None) -> Stage55SyntheticReceipt:
        if evidence_source != "LOCAL_SYNTHETIC_TEST_ONLY":
            raise Stage55SyntheticBookBlocked("Only synthetic cancellation simulation accepted")
        return self._record(
            operation_id=cancel_id, kind="CANCEL", order_id=order_id,
            expected_revision=expected_revision,
            expected_journal_tip=expected_journal_tip,
        )

    def record_synthetic_close(self, request: SyntheticCloseRequest, *, authorization: SyntheticCloseAuthorization):
        if not isinstance(request,SyntheticCloseRequest):
            raise Stage55SyntheticBookBlocked('Typed synthetic SELL-to-close request required')
        return self._record(operation_id=request.operation_id,kind='CLOSE',order_id=request.order_id,
            symbol=request.symbol,qty=request.quantity,price=request.price_cents,fee=request.fee_cents,
            close_request=request,close_authorization=authorization)

    @staticmethod
    def _position_state(order):
        if order['filled']==0:
            return 'NO_POSITION'
        if order['filled']==order['closed']:
            return 'CLOSED_LONG'
        return 'PARTIALLY_CLOSED_LONG' if order['closed'] else 'OPEN_LONG'

    def _order_snapshot(self, oid, item):
        pending=item['state'] in ('PENDING_SYNTHETIC','PARTIAL_SYNTHETIC')
        unfilled=item['qty']-item['filled']
        hold=(unfilled*item['limit']+item['fee_budget']-item['fee_spent']) if pending else 0
        contract=self._fo_boundary.position_contract(item['symbol']) if self._fo_boundary is not None else {}
        return Stage83LocalSyntheticOrder(
            order_id=oid,symbol=item['symbol'],state=item['state'],quantity=item['qty'],
            filled_quantity=item['filled'],unfilled_quantity=unfilled,open_hold_cents=hold,
            limit_price_cents=item['limit'],paid_notional_cents=item['paid_notional'],
            paid_fees_cents=item['fee_spent']+item['exit_fees'],closed_quantity=item['closed'],
            open_quantity=item['filled']-item['closed'],remaining_premium_cents=item['open_premium'],
            remaining_entry_fees_cents=item['open_fees'],entry_fees_cents=item['fee_spent'],
            exit_fees_cents=item['exit_fees'],exit_proceeds_cents=item['exit_proceeds'],
            realized_gross_pnl_cents=item['realized_gross'],realized_net_pnl_cents=item['realized_net'],
            contract_sha256=contract.get('contract_sha256',''),option_type=contract.get('option_type',''),
            lot_size=contract.get('lot_size',0),last_fill_epoch=item['last_fill_epoch'],
            closing_events=tuple(item['closes']), underlying=contract.get("underlying", ""))

    def synthetic_mark_to_market(self, quotes):
        if self._fo_boundary is None:
            raise Stage55SyntheticBookBlocked('Selected synthetic F&O account required for MTM')
        try:
            return value_positions(self._fo_boundary,self.snapshot_local_synthetic_portfolio(),quotes,
                                   now_epoch=self._validated_clock_epoch())
        except SyntheticFORiskBlocked as exc:
            raise Stage55SyntheticBookBlocked('Synthetic valuation denied: '+str(exc)) from exc

    def synthetic_valued_snapshot(self, quotes):
        if self._fo_boundary is None:
            raise Stage55SyntheticBookBlocked('Selected F&O boundary required')
        snapshot=self.snapshot_local_synthetic_portfolio()
        try:
            valuation=value_positions(self._fo_boundary,snapshot,quotes,now_epoch=self._validated_clock_epoch())
        except SyntheticFORiskBlocked as exc:
            raise Stage55SyntheticBookBlocked('Synthetic performance valuation denied: '+str(exc)) from exc
        return snapshot,valuation

    def snapshot_local_synthetic_portfolio(self) -> Stage83LocalSyntheticLedgerSnapshot:
        """One coherent read-only SQLite snapshot of orders, holds and stop.

        This is NOT a global capital balance or a real F&O positions book.
        """
        try:
            with self._conn(read_only=True) as conn:
                conn.execute("BEGIN")
                entries, cash, reserved, notional, fees, rev, tip = self._replay_checked(conn)
                risk = conn.execute(
                    "SELECT scope_sha,stopped,risk_revision FROM execution_local_risk WHERE singleton=1"
                ).fetchone()
                if (risk is None or risk[0] != self._scope
                        or type(risk[1]) is not int or risk[1] not in (0, 1)
                        or type(risk[2]) is not int or not 0 <= risk[2] <= 100000):
                    raise Stage55SyntheticBookBlocked("Snapshot local risk state invalid")
                rows = []
                total_held = 0
                for oid, item in sorted(entries.items()):
                    row=self._order_snapshot(oid,item)
                    total_held+=row.open_hold_cents
                    rows.append(row)
                if total_held != reserved:
                    raise Stage55SyntheticBookBlocked("Snapshot holds do not match replay")
                self._verify_file_identity()
                conn.commit()
                return Stage83LocalSyntheticLedgerSnapshot(
                    account_id=self.account_id, initial_cents=self.starting_cents,
                    cash_cents=cash, reserved_cents=reserved,
                    available_cents=cash-reserved,
                    paid_notional_cents=notional, paid_fees_cents=fees,
                    journal_revision=rev, journal_tip=tip,
                    kill_switch_active=bool(risk[1]), risk_revision=risk[2],
                    orders=tuple(rows),
                    ledger_scope_sha256=self._scope,
                    exit_proceeds_cents=sum(o.exit_proceeds_cents for o in rows),
                    entry_fees_cents=sum(o.entry_fees_cents for o in rows),
                    exit_fees_cents=sum(o.exit_fees_cents for o in rows),
                    remaining_cost_basis_cents=sum(o.remaining_premium_cents+o.remaining_entry_fees_cents for o in rows),
                    realized_gross_pnl_cents=sum(o.realized_gross_pnl_cents for o in rows),
                    realized_net_pnl_cents=sum(o.realized_net_pnl_cents for o in rows),
                    gross_entry_commitment_cents=sum(o.paid_notional_cents+o.entry_fees_cents for o in rows)+reserved,
                    realized_risk=_realized_risk(entries, self.starting_cents) if self._fo_boundary is not None else None,
                )
        except sqlite3.Error as exc:
            raise Stage55SyntheticBookBlocked("Local portfolio snapshot unavailable") from exc

    def inspect_local_synthetic_risk_state(self) -> Stage82LocalSyntheticRiskState:
        """Read one coherent same-DB snapshot; NOT authenticated risk telemetry."""
        try:
            with self._conn(read_only=True) as conn:
                conn.execute("BEGIN")
                ledger = self._replay_checked(conn)
                row = conn.execute(
                    "SELECT scope_sha, stopped, risk_revision FROM execution_local_risk WHERE singleton=1"
                ).fetchone()
                if (row is None or row[0] != self._scope
                        or type(row[1]) is not int or row[1] not in (0, 1)
                        or type(row[2]) is not int or not 0 <= row[2] <= 100000):
                    raise Stage55SyntheticBookBlocked("Local synthetic risk state unavailable")
                self._verify_file_identity()
                conn.commit()
                return Stage82LocalSyntheticRiskState(
                    account_id=self.account_id, kill_switch_active=bool(row[1]),
                    risk_revision=row[2], book_revision=ledger[5],
                )
        except sqlite3.Error as exc:
            raise Stage55SyntheticBookBlocked("Failed to inspect local synthetic risk state") from exc

    @property
    def selected_fo_boundary_sha256(self) -> str | None:
        """Configuration identity only; never exports the verification key."""
        return self._fo_boundary.digest if self._fo_boundary is not None else None

    def selected_fo_source_contract(self, symbol: str) -> tuple[str, str, str]:
        """Public research provenance hashes only, with no key or authority."""
        packets = [] if self._fo_boundary is None else [
            p for p in self._fo_boundary.packets if p.option_symbol == symbol
        ]
        if len(packets) != 1:
            raise Stage55SyntheticBookBlocked("Unknown selected F&O research contract")
        p = packets[0]
        return p.source_stage71_sha256, p.source_stage72_sha256, p.stage73_review_sha256

    def selected_fo_realized_veto_reasons(self, realized):
        """Read-only policy projection, not permission to open or fill."""
        if self._fo_boundary is None:
            raise Stage55SyntheticBookBlocked("Selected F&O contract required")
        return _realized_veto_reasons(realized, self._fo_boundary.policy)

    def selected_fo_lot_size(self, symbol: str) -> int:
        """Return the pinned lot for the selected synthetic option."""
        if self._fo_boundary is None:
            raise Stage55SyntheticBookBlocked("Selected F&O contract required")
        return self._fo_boundary.position_contract(symbol)["lot_size"]

    def set_local_synthetic_kill_switch(
        self, *, active: bool, operation_id: str,
    ) -> Stage82LocalSyntheticRiskState:
        """UNAUTHENTICATED test-only stop/resume. No global safety authority."""
        if type(active) is not bool:
            raise Stage55SyntheticBookBlocked("Local kill switch requires explicit bool")
        _id(operation_id, "Local risk operation ID")
        if self._fo_boundary is not None and not active:
            raise Stage55SyntheticBookBlocked("Protected synthetic F&O stop cannot be rearmed by legacy API")
        try:
            with self._conn() as conn:
                conn.execute("BEGIN IMMEDIATE")
                ledger = self._replay_checked(conn)
                row = conn.execute(
                    "SELECT scope_sha, stopped, risk_revision FROM execution_local_risk WHERE singleton=1"
                ).fetchone()
                if (row is None or row[0] != self._scope
                        or type(row[1]) is not int or row[1] not in (0, 1)
                        or type(row[2]) is not int or not 0 <= row[2] < 100000):
                    raise Stage55SyntheticBookBlocked("Invalid local kill switch revision")
                updated = conn.execute(
                    "UPDATE execution_local_risk SET stopped=?, risk_revision=? "
                    "WHERE singleton=1 AND scope_sha=? AND risk_revision=?",
                    (int(active), row[2] + 1, self._scope, row[2]),
                ).rowcount
                if updated != 1:
                    raise Stage55SyntheticBookBlocked("Local kill switch CAS failed")
                self._verify_file_identity()
                conn.commit()
                return Stage82LocalSyntheticRiskState(
                    account_id=self.account_id, kill_switch_active=active,
                    risk_revision=row[2] + 1, book_revision=ledger[5],
                )
        except sqlite3.Error as exc:
            raise Stage55SyntheticBookBlocked("Local risk state update failed") from exc

    def inspect(self) -> Stage55SyntheticStatus:
        try:
            with self._conn(read_only=True) as conn:
                conn.execute("BEGIN")
                orders, cash, held, notional, fees, rev, tip = self._replay_checked(conn)
                risk=conn.execute("SELECT scope_sha,stopped,risk_revision FROM execution_local_risk WHERE singleton=1").fetchone()
                if (risk is None or risk[0]!=self._scope or type(risk[1]) is not int
                        or risk[1] not in (0,1) or type(risk[2]) is not int
                        or not 0<=risk[2]<=100000):
                    raise Stage55SyntheticBookBlocked("Local risk state invalid")
                self._verify_file_identity()
                conn.commit()
            counts = {state: sum(x["state"] == state for x in orders.values())
                      for state in ("PENDING_SYNTHETIC", "PARTIAL_SYNTHETIC",
                                    "FILLED_SYNTHETIC", "CANCELLED_SYNTHETIC")}
            return Stage55SyntheticStatus(
                self.account_id, self.starting_cents, cash, held, cash - held,
                notional, fees, len(orders), counts["PENDING_SYNTHETIC"],
                counts["PARTIAL_SYNTHETIC"], counts["FILLED_SYNTHETIC"],
                counts["CANCELLED_SYNTHETIC"], rev, tip, True, (),
            )
        except (Stage55SyntheticBookBlocked, SyntheticFORiskBlocked, sqlite3.Error, OSError, ValueError, TypeError):
            return Stage55SyntheticStatus(
                self.account_id, self.starting_cents, None, None, None,
                None, None, None, None, None, None, None,
                None, None, False,
                ("Single-DB synthetic journal or head integrity unavailable",),
            )
