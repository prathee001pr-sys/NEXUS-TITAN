"""Durable SQLite event store for VirtualAccount order/fill/position/cash state and crash recovery."""
from __future__ import annotations
import json
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class StaleAccountSnapshotError(RuntimeError):
    """A newer snapshot or changed file identity requires a fresh, reviewed handle."""


class DurableAccountStore:
    """ACID SQLite persistence engine for virtual account state and recovery."""

    def __init__(self, db_path: str | Path):
        # Bind this handle to one absolute regular file, not the caller's cwd.
        self.db_path = Path(db_path).absolute()
        self._file_identity: tuple[int, int] | None = None
        self._check_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        if self.db_path.exists():
            self._file_identity = self._identity()
        self._init_schema()

    def _check_path(self) -> None:
        if any(path.is_symlink() for path in (self.db_path, *self.db_path.parents)):
            raise StaleAccountSnapshotError("Account database identity cannot use symlink aliases")

    def _identity(self) -> tuple[int, int]:
        try:
            self._check_path()
            info = self.db_path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StaleAccountSnapshotError("Account database identity must be a single regular file")
            return info.st_dev, info.st_ino
        except OSError as exc:
            raise StaleAccountSnapshotError("Account database identity unavailable; manual recovery required") from exc

    def _verify_identity(self) -> None:
        if self._identity() != self._file_identity:
            raise StaleAccountSnapshotError("Account database identity changed; manual recovery required")

    @contextmanager
    def _connect(self, *, read_only: bool = False, initialize: bool = False):
        # Only initial schema setup may create a file. Ordinary reads/writes
        # must never recreate a lost ledger. Identity is process-local, not
        # an externally anchored rollback guarantee.
        if self._file_identity is not None:
            self._verify_identity()
        elif not initialize:
            raise StaleAccountSnapshotError("Account database identity not initialized")
        else:
            self._check_path()
        mode = "ro" if read_only else "rwc" if initialize and self._file_identity is None else "rw"
        conn = sqlite3.connect(self.db_path.as_uri() + "?mode=" + mode, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            if self._file_identity is None:
                self._file_identity = self._identity()
            self._verify_identity()
            if read_only:
                conn.execute("PRAGMA query_only=ON;")
            else:
                conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            self._verify_identity()
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect(initialize=True) as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS account_state (
                    account_id TEXT PRIMARY KEY, initial_capital REAL NOT NULL,
                    added_capital REAL NOT NULL, withdrawn_capital REAL NOT NULL,
                    cash_balance REAL NOT NULL, blocked_margin REAL NOT NULL,
                    realized_pnl REAL NOT NULL, total_fees REAL NOT NULL,
                    peak_equity REAL NOT NULL DEFAULT 0, risk_per_trade_pct REAL NOT NULL DEFAULT 1.0,
                    max_portfolio_exposure_pct REAL NOT NULL DEFAULT 50.0,
                    initial_margin_pct REAL NOT NULL DEFAULT 20.0,
                    require_pretrade_risk_check INTEGER NOT NULL DEFAULT 1,
                    strict_paper_mode INTEGER NOT NULL DEFAULT 0,
                    gateway_only_mode INTEGER NOT NULL DEFAULT 0,
                    revision INTEGER NOT NULL DEFAULT 0,
                    trading_mode TEXT NOT NULL, kill_switched INTEGER NOT NULL,
                    kill_metadata_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_peers (
                    account_id TEXT PRIMARY KEY, research_path TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, order_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS positions (
                    symbol TEXT NOT NULL, account_id TEXT NOT NULL, position_json TEXT NOT NULL,
                    PRIMARY KEY (account_id, symbol)
                );
                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    account_id TEXT NOT NULL, idem_key TEXT NOT NULL,
                    PRIMARY KEY (account_id, idem_key)
                );
                CREATE TABLE IF NOT EXISTS capital_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT NOT NULL, event_json TEXT NOT NULL
                );
            """)
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(account_state)").fetchall()}
            migrations = {
                "peak_equity": "REAL NOT NULL DEFAULT 0",
                "risk_per_trade_pct": "REAL NOT NULL DEFAULT 1.0",
                "max_portfolio_exposure_pct": "REAL NOT NULL DEFAULT 50.0",
                "initial_margin_pct": "REAL NOT NULL DEFAULT 20.0",
                "require_pretrade_risk_check": "INTEGER NOT NULL DEFAULT 1",
                "strict_paper_mode": "INTEGER NOT NULL DEFAULT 0",
                "gateway_only_mode": "INTEGER NOT NULL DEFAULT 0",
                "revision": "INTEGER NOT NULL DEFAULT 0",
            }
            for column, definition in migrations.items():
                if column not in columns:
                    conn.execute(f"ALTER TABLE account_state ADD COLUMN {column} {definition}")

    @staticmethod
    def research_path(conn, account_id):
        row = conn.execute("SELECT research_path FROM research_peers WHERE account_id=?",
                           (account_id,)).fetchone()
        return row[0] if row else None

    @contextmanager
    def _capital_interlock(self, account_id, withdrawn_capital, orders, gateway_only):
        """Hold the peer's reservation lock through the local snapshot commit."""
        if not gateway_only:
            yield None
            return
        with self._connect(read_only=True) as db:
            path = self.research_path(db, account_id)
            prior = db.execute("SELECT withdrawn_capital FROM account_state WHERE account_id=?",
                               (account_id,)).fetchone()
        if path is not None and (not prior or withdrawn_capital > prior[0] or any(
                order["side"] == "BUY" and order["state"] in
                ("NEW", "PENDING_APPROVAL", "ACCEPTED", "PARTIALLY_FILLED")
                for order in orders.values())):
            from nexus_titan.shadow.research_reservation_ledger import DurableResearchShadowLedger
            with DurableResearchShadowLedger.guard_virtual_write(path, account_id, self.db_path):
                yield path
        else:
            yield path

    def save_snapshot(
        self, account_id: str, initial_capital: float, added_capital: float,
        withdrawn_capital: float, cash_balance: float, blocked_margin: float,
        realized_pnl: float, total_fees: float, peak_equity: float,
        risk_per_trade_pct: float, max_portfolio_exposure_pct: float,
        initial_margin_pct: float, require_pretrade_risk_check: bool,
        trading_mode: str, kill_switched: bool, kill_metadata: dict[str, Any],
        orders_dict: dict[str, Any], positions_dict: dict[str, Any],
        idem_keys: set[str], capital_history: list[Any],
        strict_paper_mode: bool = False,
        expected_revision: int | None = None,
        gateway_only_mode: bool = False,
    ) -> int:
        """Atomically persist the entire virtual-account snapshot.

        A durable strict-policy account cannot be silently downgraded by a
        normal snapshot update, even when the caller toggles a Python flag.
        """
        if not isinstance(strict_paper_mode, bool):
            raise ValueError("strict_paper_mode must be boolean")
        if not isinstance(gateway_only_mode, bool):
            raise ValueError("gateway_only_mode must be boolean")
        if gateway_only_mode and not strict_paper_mode:
            raise PermissionError("Gateway-only paper account requires durable strict paper policy")
        if expected_revision is not None and (
            isinstance(expected_revision, bool) or not isinstance(expected_revision, int)
            or expected_revision < 0
        ):
            raise ValueError("expected_revision must be a nonnegative integer or None")
        if strict_paper_mode and (
            trading_mode != "MANUAL_APPROVAL" or require_pretrade_risk_check is not True
        ):
            raise PermissionError("Strict paper account requires MANUAL_APPROVAL and risk checks")
        with self._capital_interlock(account_id, withdrawn_capital, orders_dict, gateway_only_mode) as peer, \
                self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            if self.research_path(conn, account_id) != peer:
                raise StaleAccountSnapshotError("Ledger pairing changed during admission")
            old = conn.execute(
                "SELECT strict_paper_mode,gateway_only_mode,revision FROM account_state WHERE account_id=?",
                (account_id,),
            ).fetchone()
            previous = old["revision"] if old is not None else None
            if previous != expected_revision:
                raise StaleAccountSnapshotError(
                    "Stale account snapshot revision; reopen a fresh account handle before retrying"
                )
            if old is not None and old["strict_paper_mode"] == 1 and not strict_paper_mode:
                raise PermissionError("Durable strict paper mode cannot be downgraded")
            if old is not None and old["gateway_only_mode"] == 1 and not gateway_only_mode:
                raise PermissionError("Durable gateway-only paper routing cannot be downgraded")
            revision = (previous or 0) + 1
            conn.execute("""
                INSERT OR REPLACE INTO account_state (
                    account_id, initial_capital, added_capital, withdrawn_capital,
                    cash_balance, blocked_margin, realized_pnl, total_fees, peak_equity,
                    risk_per_trade_pct, max_portfolio_exposure_pct, initial_margin_pct,
                    require_pretrade_risk_check, strict_paper_mode, gateway_only_mode, revision,
                    trading_mode, kill_switched, kill_metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """, (account_id, initial_capital, added_capital, withdrawn_capital,
                  cash_balance, blocked_margin, realized_pnl, total_fees, peak_equity,
                  risk_per_trade_pct, max_portfolio_exposure_pct, initial_margin_pct,
                  1 if require_pretrade_risk_check else 0,
                  1 if strict_paper_mode else 0,
                  1 if gateway_only_mode else 0, revision, trading_mode,
                  1 if kill_switched else 0, json.dumps(kill_metadata)))
            conn.execute("DELETE FROM orders WHERE account_id = ?;", (account_id,))
            for oid, data in orders_dict.items():
                conn.execute("INSERT INTO orders VALUES (?, ?, ?);", (oid, account_id, json.dumps(data)))
            conn.execute("DELETE FROM positions WHERE account_id = ?;", (account_id,))
            for symbol, data in positions_dict.items():
                conn.execute("INSERT INTO positions VALUES (?, ?, ?);", (symbol, account_id, json.dumps(data)))
            for key in idem_keys:
                conn.execute("INSERT OR IGNORE INTO idempotency_keys VALUES (?, ?);", (account_id, key))
            conn.execute("DELETE FROM capital_events WHERE account_id = ?;", (account_id,))
            for event in capital_history:
                conn.execute("INSERT INTO capital_events (account_id, event_json) VALUES (?, ?);",
                             (account_id, json.dumps(event)))
            return revision

    def revision(self, account_id: str) -> int | None:
        """Current durable generation; no multi-table snapshots are exported."""
        with self._connect(read_only=True) as con:
            row = con.execute(
                "SELECT revision FROM account_state WHERE account_id=?", (account_id,)
            ).fetchone()
            return None if row is None else int(row["revision"])

    def gateway_only(self, account_id: str) -> bool:
        with self._connect(read_only=True) as con:
            row = con.execute(
                "SELECT gateway_only_mode FROM account_state WHERE account_id=?",
                (account_id,),
            ).fetchone()
            return bool(row and row["gateway_only_mode"] == 1)

    def strict_mode(self, account_id: str) -> bool:
        """Read persisted strict policy; this is not an external authority."""
        with self._connect(read_only=True) as con:
            row = con.execute(
                "SELECT strict_paper_mode FROM account_state WHERE account_id=?",
                (account_id,),
            ).fetchone()
            return bool(row and row["strict_paper_mode"] == 1)

    def load_snapshot(self, account_id: str) -> dict[str, Any] | None:
        """Recover a complete account snapshot from SQLite."""
        with self._connect(read_only=True) as conn:
            # Pin one WAL snapshot before reading the parent and child tables.
            conn.execute("BEGIN")
            row = conn.execute("SELECT * FROM account_state WHERE account_id = ?;", (account_id,)).fetchone()
            if not row:
                return None
            order_rows = conn.execute("SELECT order_id, order_json FROM orders WHERE account_id = ?;", (account_id,)).fetchall()
            position_rows = conn.execute("SELECT symbol, position_json FROM positions WHERE account_id = ?;", (account_id,)).fetchall()
            idem_rows = conn.execute("SELECT idem_key FROM idempotency_keys WHERE account_id = ?;", (account_id,)).fetchall()
            capital_rows = conn.execute("SELECT event_json FROM capital_events WHERE account_id = ? ORDER BY id ASC;", (account_id,)).fetchall()
            return {
                "state": dict(row),
                "orders": {r["order_id"]: json.loads(r["order_json"]) for r in order_rows},
                "positions": {r["symbol"]: json.loads(r["position_json"]) for r in position_rows},
                "idem_keys": {r["idem_key"] for r in idem_rows},
                "capital_history": [json.loads(r["event_json"]) for r in capital_rows],
            }
