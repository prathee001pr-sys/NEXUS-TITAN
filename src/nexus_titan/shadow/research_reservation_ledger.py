"""Stage 19: isolated SQLite research-only shadow reservation and replay ledger.

Guarded paper deployment pairs serialize admissions with their virtual account.
No broker, strategy promotion or live trading. BUY-only option-premium projections.
Persisting caller-supplied research events does NOT authenticate market fills.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

from nexus_titan.cost.charges import IndianCostConfig
from nexus_titan.core.permissions import Action, Decision, decide
from nexus_titan.core.config import deployment_paper_entries_blocked, GLOBAL_PAPER_CUTOVER_NOT_VERIFIED
from nexus_titan.risk.portfolio_risk import PortfolioRiskConfig
from nexus_titan.data.instrument_master import PointInTimeContractSpec
from nexus_titan.simulation.options_order_reconciliation import (
    ResearchFillEvent, reconcile_options_research_order,
)

_INDIA = ZoneInfo("Asia/Kolkata")
_CENT = Decimal("0.01")
_GENESIS = "0" * 64


class ResearchLedgerError(ValueError):
    """Reject an entire SQLite transaction without changing saved state."""


@dataclass(frozen=True, slots=True)
class ResearchLedgerStatus:
    account_id: str
    starting_capital: float
    cash_balance: float
    reserved_cash: float
    available_cash: float
    open_order_count: int
    closed_order_count: int
    cancelled_order_count: int
    option_inventory: tuple[tuple[str, int], ...]
    audit_event_count: int
    live_orders_transmitted: int = 0
    approved_for_strategy_promotion: bool = False


@dataclass(frozen=True, slots=True)
class GuardedBuyAdmission:
    """Untrusted quote / risk state rechecked under SQLite transaction.

    Used only for guarded *research* ledger, not external broker admission.
    """

    paper_trading_enabled: bool
    risk_config: "PortfolioRiskConfig"
    stop_price: float
    bid: float
    ask: float
    ask_quantity: int
    expected_edge_bps: float
    slippage_bps: float
    realized_daily_loss_pct: float
    consecutive_losses: int
    current_drawdown_pct: float


def _money_cents(value: float, label: str, *, allow_zero: bool = True) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ResearchLedgerError(f"{label} must be finite money")
    try:
        amount = Decimal(str(value))
    except (ValueError, InvalidOperation) as exc:
        raise ResearchLedgerError(f"{label} must be finite money") from exc
    if not amount.is_finite() or amount < 0 or (not allow_zero and amount == 0):
        raise ResearchLedgerError(f"{label} must be finite {'non-negative' if allow_zero else 'positive'} money")
    try:
        rounded = amount.quantize(_CENT)
    except InvalidOperation as exc:
        raise ResearchLedgerError(f"{label} exceeds research account bounds") from exc
    if amount != rounded:
        raise ResearchLedgerError(f"{label} must be accurate to two decimal places")
    cents = int(amount * 100)
    if cents > 9_000_000_000_000:
        raise ResearchLedgerError(f"{label} exceeds research account bounds")
    return cents


def _valid_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ResearchLedgerError(f"{label} must be a non-empty identifier (max 128 chars)")
    return value.strip()


def _valid_contract(contract: PointInTimeContractSpec, when: datetime) -> None:
    if not isinstance(contract, PointInTimeContractSpec) or contract.exchange.upper() != "NSE" or contract.segment != "OPTIONS":
        raise ResearchLedgerError("NSE OPTIONS point-in-time contract required")
    if not contract.source_verified or not contract.source_reference or contract.expiry_date is None:
        raise ResearchLedgerError("Contract metadata needs an explicit reviewed source and expiry")
    day = when.astimezone(_INDIA).date()
    if not contract.effective_from <= day <= contract.effective_to or day > contract.expiry_date:
        raise ResearchLedgerError("Contract metadata not effective on requested India date")


def _instrument_key(contract: PointInTimeContractSpec, strike: float, option_type: str) -> str:
    if option_type not in ("CE", "PE"):
        raise ResearchLedgerError("option_type must be CE or PE")
    if isinstance(strike, bool) or not isinstance(strike, (int, float)) or not math.isfinite(strike) or strike <= 0:
        raise ResearchLedgerError("strike must be finite and positive")
    if (isinstance(contract.strike_step, bool) or not isinstance(contract.strike_step, (int, float))
            or not math.isfinite(contract.strike_step) or contract.strike_step <= 0):
        raise ResearchLedgerError("Contract strike-step metadata invalid")
    grid = Decimal(str(strike)) / Decimal(str(contract.strike_step))
    if abs(grid - grid.to_integral_value()) > Decimal("0.000001"):
        raise ResearchLedgerError("strike not on contract grid")
    return "|".join((
        "NSE", contract.symbol.strip().upper(), contract.underlying.strip().upper(),
        contract.expiry_date.isoformat(), str(Decimal(str(strike)).normalize()), option_type,
        str(contract.lot_size), contract.source_reference.strip(),
    ))


class DurableResearchShadowLedger:
    """Single-host, transactional, BUY-only, simulated capital-reservation ledger.

    Cross-process SQLite BEGIN IMMEDIATE serializes multi-order reservations.
    Existing account opening capital must match exactly on restart. All audit
    records have a SHA-256 link and a post-state digest (corruption detection,
    NOT adversarial authentication).
    """

    def __init__(
        self, db_path: str | Path, *, account_id: str,
        starting_capital: float, guarded_paper_mode: bool = False,
    ) -> None:
        if not isinstance(guarded_paper_mode, bool):
            raise ResearchLedgerError("guarded_paper_mode must be explicit boolean")
        self.db_path = Path(db_path)
        if str(self.db_path) == ":memory:":
            raise ResearchLedgerError("Durability requires a file-backed SQLite path")
        self.db_path = self.db_path.absolute()
        self.account_id = _valid_id(account_id, "account_id")
        initial_cents = _money_cents(starting_capital, "starting_capital", allow_zero=False)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._transaction(initialize=True) as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    account_id TEXT PRIMARY KEY,
                    initial_cents INTEGER NOT NULL,
                    cash_cents INTEGER NOT NULL,
                    reserved_cents INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reservations (
                    account_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    instrument_key TEXT NOT NULL,
                    option_type TEXT NOT NULL,
                    strike TEXT NOT NULL,
                    lots INTEGER NOT NULL,
                    quantity INTEGER NOT NULL,
                    max_price_cents INTEGER NOT NULL,
                    fee_buffer_cents INTEGER NOT NULL,
                    held_cents INTEGER NOT NULL,
                    as_of_utc TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('OPEN','CLOSED','CANCELLED')),
                    filled_quantity INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (account_id, order_id)
                );
                CREATE TABLE IF NOT EXISTS replay_ids (
                    account_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    PRIMARY KEY (account_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS inventory (
                    account_id TEXT NOT NULL,
                    instrument_key TEXT NOT NULL,
                    quantity INTEGER NOT NULL CHECK(quantity >= 0),
                    PRIMARY KEY (account_id, instrument_key)
                );
                CREATE TABLE IF NOT EXISTS audit (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    record_hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS virtual_peers (
                    account_id TEXT PRIMARY KEY, virtual_path TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS account_safety (
                    account_id TEXT PRIMARY KEY,
                    mode TEXT NOT NULL CHECK(mode IN ('GUARDED_PAPER'))
                );
            """)
            # executescript commits the transaction opened by _transaction.
            con.execute("BEGIN IMMEDIATE")
            account = con.execute(
                "SELECT initial_cents FROM accounts WHERE account_id=?", (self.account_id,)
            ).fetchone()
            if account is None:
                con.execute(
                    "INSERT INTO accounts VALUES (?, ?, ?, 0)",
                    (self.account_id, initial_cents, initial_cents),
                )
                if guarded_paper_mode:
                    con.execute(
                        "INSERT INTO account_safety(account_id,mode) VALUES (?,'GUARDED_PAPER')",
                        (self.account_id,),
                    )
                self._audit(con, {"type": "INITIAL", "capital_cents": initial_cents})
            elif account["initial_cents"] != initial_cents:
                raise ResearchLedgerError("Restart starting_capital differs from stored account")
            self._verify(con)
            if guarded_paper_mode and not self._guarded_mode(con):
                raise ResearchLedgerError("Existing legacy research ledger requires explicit guarded-mode migration")

    @contextmanager
    def _transaction(self, *, initialize=False):
        mode = "rwc" if initialize else "rw"
        con = sqlite3.connect(self.db_path.as_uri() + "?mode=" + mode, uri=True, timeout=10.0)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA busy_timeout=10000")
            con.execute("PRAGMA foreign_keys=ON")
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def _peer(self, con):
        row = con.execute("SELECT virtual_path FROM virtual_peers WHERE account_id=?",
                          (self.account_id,)).fetchone()
        return row[0] if row else None

    def pair_virtual(self, store):
        """One-way deployment binding. Lock research before virtual on every path."""
        path = str(store.db_path)
        with self._transaction() as con:
            self._verify(con)
            previous = self._peer(con)
            if not self._guarded_mode(con) or previous not in (None, path):
                raise ResearchLedgerError("Research ledger already paired or unguarded")
            with store._connect() as virtual:
                virtual.execute("BEGIN IMMEDIATE")
                reverse = store.research_path(virtual, self.account_id)
                if reverse not in (None, str(self.db_path)) or (previous and not reverse):
                    raise ResearchLedgerError("Conflicting or incomplete ledger pairing")
                if reverse is None:
                    virtual.execute("INSERT INTO research_peers VALUES (?,?)",
                                    (self.account_id, str(self.db_path)))
            # A crash between commits leaves a blocked virtual account. Opening
            # the same pair can finish the binding without crediting any cash.
            if not previous:
                con.execute("INSERT INTO virtual_peers VALUES (?,?)", (self.account_id, path))
                self._audit(con, {"type": "PAIR_VIRTUAL"})

    @classmethod
    @contextmanager
    def guard_virtual_write(cls, path, account_id, virtual_path):
        """Open an existing peer without creating schema or provisioning capital."""
        ledger = cls.__new__(cls)
        ledger.db_path, ledger.account_id = Path(path), account_id
        with ledger._transaction() as con:
            status = ledger._status_from_connection(con)
            if (ledger._peer(con) != str(virtual_path) or not ledger._guarded_mode(con)
                    or status.reserved_cash or status.open_order_count or status.option_inventory):
                raise PermissionError("Paired research account unavailable or committed")
            yield

    def _check_virtual_peer(self, con):
        path = self._peer(con)
        if path is None:
            return
        # The research write lock excludes virtual BUYs and withdrawals until
        # commit. Read the durable snapshot, never a cached session handle.
        from nexus_titan.virtual.durable_store import DurableAccountStore
        from nexus_titan.virtual.order_manager import VirtualOrder, OrderState
        peer = Path(path)
        if peer.is_symlink() or not peer.is_file() or peer.stat().st_nlink != 1:
            raise ResearchLedgerError("Paired virtual ledger unavailable")
        with closing(sqlite3.connect(peer.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            args = (self.account_id,)
            row = db.execute("SELECT * FROM account_state WHERE account_id=?", args).fetchone()
            if (not row or DurableAccountStore.research_path(db, self.account_id) != str(self.db_path)
                    or row["strict_paper_mode"] != 1 or row["gateway_only_mode"] != 1
                    or row["require_pretrade_risk_check"] != 1 or row["trading_mode"] != "MANUAL_APPROVAL"
                    or row["kill_switched"] != 0 or row["blocked_margin"] != 0
                    or not math.isfinite(row["cash_balance"]) or row["cash_balance"] < row["initial_capital"]
                    or row["initial_capital"] != self._initial_cents(con) / 100
                    or db.execute("SELECT 1 FROM positions WHERE account_id=? LIMIT 1", args).fetchone()):
                raise ResearchLedgerError("Paired virtual account is unsafe, depleted or not flat")
            for order in db.execute("SELECT order_json FROM orders WHERE account_id=?", args):
                state = VirtualOrder.from_dict(json.loads(order[0])).state
                if state not in (OrderState.CANCELLED, OrderState.REJECTED, OrderState.FILLED, OrderState.EXPIRED):
                    raise ResearchLedgerError("Paired virtual account has unfinished orders")

    def _initial_cents(self, con):
        return con.execute("SELECT initial_cents FROM accounts WHERE account_id=?", (self.account_id,)).fetchone()[0]

    def _state_digest(self, con) -> str:
        ac = con.execute(
            "SELECT initial_cents,cash_cents,reserved_cents FROM accounts WHERE account_id=?",
            (self.account_id,),
        ).fetchone()
        if ac is None:
            raise ResearchLedgerError("Research account missing")
        orders = [tuple(row) for row in con.execute(
            "SELECT order_id,instrument_key,lots,quantity,max_price_cents,fee_buffer_cents,"
            "held_cents,as_of_utc,status,filled_quantity FROM reservations "
            "WHERE account_id=? ORDER BY order_id", (self.account_id,),
        )]
        inventory = [tuple(row) for row in con.execute(
            "SELECT instrument_key,quantity FROM inventory WHERE account_id=? ORDER BY instrument_key",
            (self.account_id,),
        )]
        replay = [tuple(row) for row in con.execute(
            "SELECT event_id,order_id FROM replay_ids WHERE account_id=? ORDER BY event_id",
            (self.account_id,),
        )]
        state = {"account": tuple(ac), "orders": orders, "inventory": inventory, "replay": replay}
        # Legacy journals retain exact original digest. Once strict mode is
        # enabled the persistent policy becomes hash-bound to every new state.
        if self._guarded_mode(con):
            state["safety_mode"] = "GUARDED_PAPER"
        peer = self._peer(con)
        if peer:
            state["virtual_peer"] = peer
        blob = json.dumps(state, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(blob.encode()).hexdigest()

    def _audit(self, con, event: dict) -> None:
        previous = con.execute(
            "SELECT record_hash FROM audit WHERE account_id=? ORDER BY sequence DESC LIMIT 1",
            (self.account_id,),
        ).fetchone()
        prev = previous["record_hash"] if previous else _GENESIS
        payload = json.dumps(
            {"event": event, "post_state_sha256": self._state_digest(con)},
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        )
        digest = hashlib.sha256((prev + "|" + payload).encode()).hexdigest()
        con.execute(
            "INSERT INTO audit(account_id,previous_hash,payload_json,record_hash) VALUES(?,?,?,?)",
            (self.account_id, prev, payload, digest),
        )

    def _verify(self, con) -> int:
        expected = _GENESIS
        rows = con.execute(
            "SELECT previous_hash,payload_json,record_hash FROM audit "
            "WHERE account_id=? ORDER BY sequence ASC", (self.account_id,),
        ).fetchall()
        if not rows:
            raise ResearchLedgerError("Missing durable audit chain")
        for row in rows:
            if row["previous_hash"] != expected or hashlib.sha256(
                (expected + "|" + row["payload_json"]).encode()
            ).hexdigest() != row["record_hash"]:
                raise ResearchLedgerError("Research ledger audit chain corrupted")
            expected = row["record_hash"]
        try:
            last = json.loads(rows[-1]["payload_json"])
            if last["post_state_sha256"] != self._state_digest(con):
                raise ResearchLedgerError("Research ledger state does not match audit")
        except (TypeError, KeyError, json.JSONDecodeError) as exc:
            raise ResearchLedgerError("Research ledger audit payload invalid") from exc
        ac = con.execute(
            "SELECT cash_cents,reserved_cents FROM accounts WHERE account_id=?",
            (self.account_id,),
        ).fetchone()
        reserved = con.execute(
            "SELECT COALESCE(SUM(held_cents),0) AS held FROM reservations "
            "WHERE account_id=? AND status='OPEN'", (self.account_id,),
        ).fetchone()["held"]
        if ac["reserved_cents"] != reserved or ac["reserved_cents"] < 0 or ac["cash_cents"] < reserved:
            raise ResearchLedgerError("Research ledger reservation conservation failed")
        return len(rows)

    def verify_integrity(self) -> bool:
        with self._transaction() as con:
            self._verify(con)
        return True

    @property
    def guarded_paper_mode(self) -> bool:
        """Read persistent account policy, not a mutable process-local switch."""
        with self._transaction() as con:
            self._verify(con)
            return self._guarded_mode(con)

    def _guarded_mode(self, con) -> bool:
        row = con.execute(
            "SELECT mode FROM account_safety WHERE account_id=?", (self.account_id,)
        ).fetchone()
        return row is not None and row["mode"] == "GUARDED_PAPER"

    def enable_guarded_paper_mode(self) -> None:
        """Irreversibly harden an EMPTY legacy research account, atomically.

        Caller cannot disable this via constructor argument or mode setter.
        Existing inventory and unclosed reservations require a separate,
        human-reviewed migration; this method refuses such accounts.
        """
        with self._transaction() as con:
            self._verify(con)
            if self._guarded_mode(con):
                return
            has_inventory = con.execute(
                "SELECT 1 FROM inventory WHERE account_id=? AND quantity>0 LIMIT 1",
                (self.account_id,),
            ).fetchone()
            has_orders = con.execute(
                "SELECT 1 FROM reservations WHERE account_id=? AND status='OPEN' LIMIT 1",
                (self.account_id,),
            ).fetchone()
            if has_inventory or has_orders:
                raise ResearchLedgerError("Cannot enable guarded admission with outstanding inventory or reservations")
            con.execute(
                "INSERT INTO account_safety(account_id,mode) VALUES(?,'GUARDED_PAPER')",
                (self.account_id,),
            )
            self._audit(con, {"type": "ENABLE_GUARDED_PAPER", "no_live_routing": True})
            self._verify(con)

    def _check_atomic_guarded_buy(
        self, con, *, contract: PointInTimeContractSpec,
        strike: float, option_type: str, lots: int, max_unit_premium: float,
        context: "GuardedBuyAdmission",
        available_cents: int,
    ) -> None:
        """Repeat permission/risk/veto under the same SQLite BEGIN IMMEDIATE."""
        from nexus_titan.risk.authoritative_risk import AuthoritativeRiskEngine
        from nexus_titan.risk.portfolio_risk import PortfolioRiskConfig, PortfolioRiskManager
        from nexus_titan.research.adversarial_red_team import TradeProposal, challenge_trade
        if not isinstance(context, GuardedBuyAdmission):
            raise ResearchLedgerError("Guarded-paper account requires atomic risk admission inputs")
        if not isinstance(context.paper_trading_enabled, bool):
            raise ResearchLedgerError("Atomic admission: explicit boolean PAPER_TRADE permission required")
        if decide(Action.PAPER_TRADE, paper_trading_enabled=context.paper_trading_enabled) is not Decision.ALLOW:
            raise ResearchLedgerError("Atomic admission: PAPER_TRADE permission denied")
        if (con.execute("SELECT 1 FROM reservations WHERE account_id=? AND status='OPEN' LIMIT 1",
                        (self.account_id,)).fetchone()
            or con.execute("SELECT 1 FROM inventory WHERE account_id=? AND quantity>0 LIMIT 1",
                           (self.account_id,)).fetchone()):
            raise ResearchLedgerError("Atomic admission: guarded ledger must be flat with no pending orders")
        if not isinstance(context.risk_config, PortfolioRiskConfig):
            raise ResearchLedgerError("Atomic admission: exact risk config required")
        values = (
            context.stop_price, context.bid, context.ask,
            context.expected_edge_bps, context.slippage_bps,
            context.realized_daily_loss_pct, context.current_drawdown_pct,
        )
        if any(isinstance(v, bool) or not isinstance(v, (int,float))
               or not math.isfinite(v) or v < 0 for v in values):
            raise ResearchLedgerError("Atomic admission: risk/quote inputs must be finite nonnegative numbers")
        if (context.ask <= 0 or context.bid <= 0 or context.ask < context.bid
                or context.stop_price <= 0 or context.stop_price >= context.ask
                or context.ask > max_unit_premium):
            raise ResearchLedgerError("Atomic admission: invalid bid/ask, stop or maximum premium")
        if (isinstance(context.ask_quantity, bool) or not isinstance(context.ask_quantity, int)
                or context.ask_quantity < 1):
            raise ResearchLedgerError("Atomic admission: strictly positive displayed ask depth required")
        if (isinstance(context.consecutive_losses, bool) or not isinstance(context.consecutive_losses, int)
                or context.consecutive_losses < 0):
            raise ResearchLedgerError("Atomic admission: invalid consecutive-loss count")
        capital = available_cents / 100
        quantity = lots * contract.lot_size
        risk_kwargs = dict(
            capital=capital, entry_price=max_unit_premium, stop_price=context.stop_price,
            current_exposure=0.0, current_open_positions=0,
            realized_daily_loss_pct=context.realized_daily_loss_pct,
            consecutive_losses=context.consecutive_losses,
            current_drawdown_pct=context.current_drawdown_pct, side="BUY",
        )
        auto = AuthoritativeRiskEngine(context.risk_config).size_and_validate(
            symbol=contract.symbol, lot_size=contract.lot_size,
            tick_size=contract.tick_size, **risk_kwargs,
        )
        if not auto.approved or auto.quantity < quantity:
            raise ResearchLedgerError("Atomic admission: authoritative risk veto: " + auto.reason)
        exact = PortfolioRiskManager(context.risk_config).evaluate_order(
            spec=contract.to_instrument_spec(), **risk_kwargs,
        )
        if not exact.approved or exact.quantity < quantity:
            raise ResearchLedgerError("Atomic admission: exact-contract risk veto: " + exact.reason)
        mid = (context.ask + context.bid) / 2
        spread_bps = (context.ask - context.bid) / mid * 10000
        red = challenge_trade(TradeProposal(
            side="BUY", entry=context.ask, stop=context.stop_price, target=None,
            spread_bps=spread_bps, slippage_bps=context.slippage_bps,
            expected_edge_bps=context.expected_edge_bps,
            liquidity_available=context.ask_quantity, order_quantity=quantity,
        ))
        if red.veto_recommended:
            raise ResearchLedgerError("Atomic admission: independent Red-Team veto")
        # These are untrusted caller-supplied risk metrics and quote evidence;
        # neither this method nor the provider references authenticate them.

    def reserve_buy(
        self, *, order_id: str, contract: PointInTimeContractSpec,
        strike: float, option_type: str, lots: int, as_of: datetime,
        max_unit_premium: float, fee_buffer: float = 25.0,
    ) -> None:
        """Legacy scenario reservation; blocked permanently in guarded mode."""
        self._reserve_buy_impl(
            order_id=order_id, contract=contract, strike=strike,
            option_type=option_type, lots=lots, as_of=as_of,
            max_unit_premium=max_unit_premium, fee_buffer=fee_buffer,
            guarded_context=None,
        )

    def reserve_buy_guarded(
        self, *, order_id: str, contract: PointInTimeContractSpec,
        strike: float, option_type: str, lots: int, as_of: datetime,
        max_unit_premium: float, fee_buffer: float,
        admission: "GuardedBuyAdmission",
    ) -> None:
        """Require transaction-bound permission, risk, exact contract and veto."""
        self._reserve_buy_impl(
            order_id=order_id, contract=contract, strike=strike,
            option_type=option_type, lots=lots, as_of=as_of,
            max_unit_premium=max_unit_premium, fee_buffer=fee_buffer,
            guarded_context=admission,
        )

    def _reserve_buy_impl(
        self, *, order_id: str, contract: PointInTimeContractSpec,
        strike: float, option_type: str, lots: int, as_of: datetime,
        max_unit_premium: float, fee_buffer: float,
        guarded_context: "GuardedBuyAdmission | None",
    ) -> None:
        """Research-only mutation; safety policy checked inside DB lock."""
        oid = _valid_id(order_id, "order_id")
        if not isinstance(as_of, datetime) or as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ResearchLedgerError("as_of must be timezone-aware")
        _valid_contract(contract, as_of)
        key = _instrument_key(contract, strike, option_type)
        if isinstance(lots, bool) or not isinstance(lots, int) or not 0 < lots <= contract.max_lots_per_trade:
            raise ResearchLedgerError("Invalid whole-lot order size")
        qty = lots * contract.lot_size
        if qty > contract.freeze_quantity:
            raise ResearchLedgerError("Order exceeds contract freeze quantity")
        premium_cents = _money_cents(max_unit_premium, "max_unit_premium", allow_zero=False)
        if Decimal(premium_cents) % (Decimal(str(contract.tick_size)) * 100) != 0:
            raise ResearchLedgerError("Maximum premium must align to the contract tick")
        fee_cents = _money_cents(fee_buffer, "fee_buffer")
        held = qty * premium_cents + fee_cents
        if held > 9_000_000_000_000:
            raise ResearchLedgerError("Reservation exceeds research account bounds")
        with self._transaction() as con:
            self._verify(con)
            if deployment_paper_entries_blocked():
                raise ResearchLedgerError(GLOBAL_PAPER_CUTOVER_NOT_VERIFIED)
            ac = con.execute(
                "SELECT cash_cents,reserved_cents FROM accounts WHERE account_id=?",
                (self.account_id,),
            ).fetchone()
            if self._guarded_mode(con):
                self._check_virtual_peer(con)
                self._check_atomic_guarded_buy(
                    con, contract=contract, strike=strike, option_type=option_type,
                    lots=lots, max_unit_premium=max_unit_premium,
                    context=guarded_context,
                    available_cents=ac["cash_cents"] - ac["reserved_cents"],
                )
            elif guarded_context is not None:
                raise ResearchLedgerError("Guarded reservation needs guarded account mode")
            if held > ac["cash_cents"] - ac["reserved_cents"]:
                raise ResearchLedgerError("Insufficient unreserved virtual cash")
            if con.execute(
                "SELECT 1 FROM reservations WHERE account_id=? AND order_id=?",
                (self.account_id, oid),
            ).fetchone():
                raise ResearchLedgerError("Duplicate/replayed order_id")
            con.execute(
                "INSERT INTO reservations (account_id,order_id,instrument_key,option_type,strike,"
                "lots,quantity,max_price_cents,fee_buffer_cents,held_cents,as_of_utc,status)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,'OPEN')",
                (self.account_id, oid, key, option_type, str(strike), lots, qty,
                 premium_cents, fee_cents, held, as_of.astimezone(timezone.utc).isoformat()),
            )
            con.execute(
                "UPDATE accounts SET reserved_cents=reserved_cents+? WHERE account_id=?",
                (held, self.account_id),
            )
            self._audit(con, {
                "type": "RESERVE_BUY", "order_id": oid, "held_cents": held,
                "atomic_guarded_admission": self._guarded_mode(con),
            })

    def cancel(self, order_id: str) -> None:
        oid = _valid_id(order_id, "order_id")
        with self._transaction() as con:
            self._verify(con)
            row = con.execute(
                "SELECT held_cents,status FROM reservations WHERE account_id=? AND order_id=?",
                (self.account_id, oid),
            ).fetchone()
            if row is None or row["status"] != "OPEN":
                raise ResearchLedgerError("Only OPEN research orders can be cancelled")
            con.execute(
                "UPDATE reservations SET status='CANCELLED',held_cents=0 "
                "WHERE account_id=? AND order_id=?", (self.account_id, oid),
            )
            con.execute(
                "UPDATE accounts SET reserved_cents=reserved_cents-? WHERE account_id=?",
                (row["held_cents"], self.account_id),
            )
            self._audit(con, {"type": "CANCEL", "order_id": oid})

    def settle_buy(
        self, *, order_id: str, contract: PointInTimeContractSpec, strike: float,
        option_type: str, events: list[ResearchFillEvent] | tuple[ResearchFillEvent, ...],
        cost_config: IndianCostConfig | None = None,
    ):
        """Reconcile a terminal simulated attempt, debit filled premium, release remainder.

        A PARTIAL result is terminal in this prototype; subsequent fragments
        require a new research order/reservation, not a reopened order.
        """
        oid = _valid_id(order_id, "order_id")
        if not isinstance(events, (tuple, list)) or not events:
            raise ResearchLedgerError("Non-empty simulated event sequence required")
        with self._transaction() as con:
            self._verify(con)
            if deployment_paper_entries_blocked():
                raise ResearchLedgerError(GLOBAL_PAPER_CUTOVER_NOT_VERIFIED)
            row = con.execute(
                "SELECT * FROM reservations WHERE account_id=? AND order_id=?",
                (self.account_id, oid),
            ).fetchone()
            if row is None or row["status"] != "OPEN":
                raise ResearchLedgerError("Only OPEN research orders can be settled")
            self._check_virtual_peer(con)
            as_of = datetime.fromisoformat(row["as_of_utc"])
            _valid_contract(contract, as_of)
            key = _instrument_key(contract, strike, option_type)
            if key != row["instrument_key"] or row["option_type"] != option_type or Decimal(str(strike)) != Decimal(row["strike"]):
                raise ResearchLedgerError("Contract/strike/side differ from reserved research order")
            if any(
                not isinstance(event, ResearchFillEvent)
                or not isinstance(event.observed_at, datetime)
                or event.observed_at.tzinfo is None
                or event.observed_at.utcoffset() is None
                or event.observed_at.astimezone(timezone.utc) < as_of
                for event in events
            ):
                raise ResearchLedgerError("Invalid or pre-reservation fill event timestamp")
            ac = con.execute(
                "SELECT cash_cents FROM accounts WHERE account_id=?",
                (self.account_id,),
            ).fetchone()
            report = reconcile_options_research_order(
                events, order_id=oid, contract=contract, strike=strike,
                option_type=option_type, side="BUY",
                requested_lots=row["lots"], starting_cash=ac["cash_cents"] / 100,
                starting_inventory_quantity=0, cost_config=cost_config,
            )
            if report.live_orders_transmitted != 0 or report.approved_for_strategy_promotion:
                raise ResearchLedgerError("Real order or promotion boundary violated")
            if any(event.fragment.execution_price is not None and
                   Decimal(str(event.fragment.execution_price)) * 100 > row["max_price_cents"]
                   for event in events):
                raise ResearchLedgerError("Simulated fill exceeds reserved maximum premium")
            debit = _money_cents(
                report.filled_notional + report.conservative_fee_reserve, "total_debit",
            )
            if debit > row["held_cents"]:
                raise ResearchLedgerError("Fill and fees exceed reserved virtual capital")
            for event in events:
                try:
                    con.execute(
                        "INSERT INTO replay_ids(account_id,event_id,order_id) VALUES(?,?,?)",
                        (self.account_id, _valid_id(event.event_id, "event_id"), oid),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ResearchLedgerError("Duplicate/replayed simulated fill event across orders") from exc
            con.execute(
                "UPDATE accounts SET cash_cents=cash_cents-?, reserved_cents=reserved_cents-? "
                "WHERE account_id=?", (debit, row["held_cents"], self.account_id),
            )
            con.execute(
                "UPDATE reservations SET status='CLOSED', held_cents=0, filled_quantity=? "
                "WHERE account_id=? AND order_id=?", (report.filled_quantity, self.account_id, oid),
            )
            if report.filled_quantity:
                con.execute(
                    "INSERT INTO inventory(account_id,instrument_key,quantity) VALUES (?,?,?) "
                    "ON CONFLICT(account_id,instrument_key) DO UPDATE SET quantity=quantity+excluded.quantity",
                    (self.account_id, key, report.filled_quantity),
                )
            self._audit(con, {
                "type": "SETTLE_BUY", "order_id": oid, "simulated_event_ids": [e.event_id for e in events],
                "filled_quantity": report.filled_quantity, "debit_cents": debit,
                "released_cents": row["held_cents"] - debit,
                # Stage25 additive metadata: explicit research event time and
                # premium/fee split so day-level net P&L never guesses.
                "fill_observed_at_utc": max(e.observed_at for e in events).astimezone(timezone.utc).isoformat(),
                "buy_premium_cents": _money_cents(report.filled_notional, "buy_premium"),
                "buy_fees_cents": _money_cents(report.conservative_fee_reserve, "buy_fees"),
            })
            return report

    def status(self) -> ResearchLedgerStatus:
        with self._transaction() as con:
            return self._status_from_connection(con)

    def _status_from_connection(self, con) -> ResearchLedgerStatus:
        audited = self._verify(con)
        ac = con.execute(
            "SELECT initial_cents,cash_cents,reserved_cents FROM accounts WHERE account_id=?",
            (self.account_id,),
        ).fetchone()
        counts = {r["status"]: r["n"] for r in con.execute(
            "SELECT status, COUNT(*) AS n FROM reservations WHERE account_id=? GROUP BY status",
            (self.account_id,),
        )}
        inventory = tuple((r["instrument_key"], r["quantity"]) for r in con.execute(
            "SELECT instrument_key,quantity FROM inventory WHERE account_id=? ORDER BY instrument_key",
            (self.account_id,),
        ))
        return ResearchLedgerStatus(
            self.account_id, ac["initial_cents"] / 100, ac["cash_cents"] / 100,
            ac["reserved_cents"] / 100,
            (ac["cash_cents"] - ac["reserved_cents"]) / 100,
            counts.get("OPEN", 0), counts.get("CLOSED", 0), counts.get("CANCELLED", 0),
            inventory, audited,
        )
