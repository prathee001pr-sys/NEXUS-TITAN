"""Persistent single-session safety rehearsal. SyntheticPortfolio inputs only."""
from datetime import datetime
from decimal import Decimal as D

from nexus_titan.data.kite_readonly import _aware
from nexus_titan.operations.kite_portfolio import FRESH, SyntheticPortfolio, _Book, require
from nexus_titan.risk.portfolio_risk import PortfolioRiskConfig


class _GuardedBook(_Book):
    def __init__(self, master, initial):
        super().__init__(master, initial)
        self.reason = None
        self.stopped_at = None

    def stop(self, reason, now):
        if self.reason is None:
            self.reason = reason
            self.stopped_at = now
            self.paused = True
            self.pending.clear()
            for position in self.positions.values():
                position.update(trigger="EMERGENCY", at=now)

    def enforce(self, now):
        if self.reason:
            return
        for key in self.positions.keys() | self.pending.keys():
            if now - self.last[key].quote.source_time > FRESH:
                self.stop("STALE_FEED", now)
                return
        policy = PortfolioRiskConfig()
        equity = self.mark()
        if equity is None:
            self.stop("STALE_FEED", now)
        elif (self.initial - equity)*100 >= self.initial*D(str(policy.daily_loss_limit_pct)):
            self.stop("DAILY_LOSS", now)
        elif self.drawdown >= D(str(policy.max_drawdown_limit_pct)):
            self.stop("DRAWDOWN", now)
        elif self.losses >= policy.consecutive_loss_limit:
            self.stop("LOSS_STREAK", now)

    def risk(self, t, order, price):
        self.enforce(self.now)
        return super().risk(t, order, price)

    def apply(self, e):
        now = _aware(datetime.fromisoformat(e["received"]))
        require(now.date() == self.master.date and (self.now is None or now >= self.now),
                "Session mismatch")
        self.now = now
        if e["kind"] == "halt":
            self.stop("OPERATOR", now)
        if len(self.history) >= 479:
            self.stop("CAPACITY", now)
        self.enforce(now)
        if len(self.history) >= 480:
            require(e["kind"] == "tick" and self.positions, "Drain only")
            from nexus_titan.data.kite_stream import decode_full
            tick, = decode_full(bytes.fromhex(e["frame"]), self.master, now)
            require(tick.quote.contract.key in self.positions, "Drain only")
        if e["kind"] in ("halt", "heartbeat") or (self.reason and e["kind"] == "cancel"):
            self.history.append(dict(id=e["id"], status=self.reason or "HEALTHY",
                                     key=None, expired=[], cash=str(self.cash),
                                     realized=str(self.realized), fees=str(self.fees),
                                     equity=None if self.mark() is None else str(self.mark())))
        else:
            # A signal must never mask an exit quote after the stop latch fires.
            if self.reason and e["kind"] == "tick":
                e = dict(e, order=None)
            super().apply(e)
        self.enforce(now)

    def report(self):
        base = super().report()
        state = ("DRAINING" if self.positions else "HALTED") if self.reason else (
            "ENTRY_PAUSED" if self.paused else "MONITORING")
        return dict(base, state=state, reason=self.reason,
                    stopped_at=self.stopped_at.isoformat() if self.stopped_at else None,
                    as_of=self.now.isoformat() if self.now else None,
                    remaining_events=500-len(self.history), live_trading_authorized=False)


class GuardedPortfolio(SyntheticPortfolio):
    """Use a dedicated database and call heartbeat even when no packets arrive.

    Stops are terminal for this book. Subsequent fresh ticks can reduce exposure.
    The bounded 500-event fixture reserves the final 20 events for draining.
    """
    _schema = "guarded-portfolio-v1"
    _book = _GuardedBook

    def halt(self, eid, received):
        return self._event(eid, received, kind="halt")

    def heartbeat(self, eid, received):
        return self._event(eid, received, kind="heartbeat")

    def snapshot(self):
        """Small read-only projection without frames, strategy or credential data."""
        r = self.report()
        keys = ("state","reason","as_of","stopped_at","remaining_events","cash","equity",
                "realized","unrealized","fees","tip","synthetic","paper_order_authorized",
                "strategy_promotion_authorized","broker_orders_transmitted","live_trading_authorized")
        return dict({k:r[k] for k in keys}, schema="synthetic-supervisor.v1",
                    pending_count=len(r["pending"]), closed_count=len(r["closed"]),
                    open_units={k:p["units"] for k,p in r["positions"].items()})
