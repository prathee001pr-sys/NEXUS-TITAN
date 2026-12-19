"""Bounded, single-contract synthetic replay. No account or execution gateway writes."""
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import re
import sqlite3

from nexus_titan.data.kite_readonly import MarketDataDenied, _aware, parse_instruments
from nexus_titan.data.kite_stream import decode_full
from nexus_titan.operations.kite_paper_preview import preview_option_fill
from nexus_titan.risk.authoritative_risk import AuthoritativeRiskEngine


def _digest(data):
    return hashlib.sha256(data.encode()).hexdigest()


def _run(snapshot, key, initial, events):
    risk = AuthoritativeRiskEngine()
    contract = snapshot.resolve(key)
    cash = peak = Decimal(initial)
    cost = realized = fees = Decimal(0)
    held = losses = 0
    last = None
    outcomes = []
    for raw in events:
        row = json.loads(raw)
        now = _aware(datetime.fromisoformat(row["received"]))
        decision = _aware(datetime.fromisoformat(row["decision"]))
        tick, = decode_full(bytes.fromhex(row["frame"]), snapshot, now)
        q = tick.quote
        if (q.contract != contract or decision.date() != snapshot.date
                or last is not None and (q.source_time <= last or decision < last)):
            raise MarketDataDenied("Wrong contract, repeated quote or noncausal decision")
        last = q.source_time
        side = row["side"]
        p = preview_option_fill(q, side=side, units=row["units"], decision_time=decision,
                                review_time=now, limit_price=row["limit"], slippage_bps=row["bps"])
        n, price, fee = p.units, p.estimated_price, p.indicative_cost
        status = p.status
        equity = cash + q.bid * held
        peak = max(peak, equity)
        if n and side == "BUY":
            stop = row["stop"]
            if type(stop) is not int or not 0 < stop < price * 100 or Decimal(stop)/100 % contract.tick_size:
                raise MarketDataDenied("Valid stop in paise required")
            check = risk.size_and_validate(
                capital=float(equity), entry_price=float(price), stop_price=stop/100,
                symbol=contract.underlying, lot_size=contract.lot_size, tick_size=float(contract.tick_size),
                current_exposure=float(cost), current_open_positions=int(held > 0),
                realized_daily_loss_pct=float(max(0, -realized)*100/initial),
                current_drawdown_pct=float((peak-equity)*100/peak), consecutive_losses=losses)
            debit = price*n + fee
            if held or not check.approved or check.quantity < row["units"] or debit > cash:
                status = "VETOED"
            else:
                cash -= debit
                cost = debit
                held = n
        elif n and side == "SELL":
            if row["units"] > held:
                status = "VETOED"
            else:
                basis = cost if n == held else (cost*n/held).quantize(Decimal("0.01"))
                credit = price*n - fee
                if cash + credit < 0:
                    status = "VETOED"
                else:
                    cash += credit
                    held -= n
                    cost -= basis
                    realized += credit - basis
                    losses = losses + 1 if credit < basis else 0
        if status == "VETOED":
            n = 0
            fee = Decimal(0)
        fees += fee
        if cash + cost != initial + realized or held < 0:
            raise MarketDataDenied("Reconciliation failed")
        outcomes.append((row["id"], status, n, row["units"]-n, str(fee)))
    return dict(cash=str(cash), held=held, basis=str(cost), realized=str(realized),
                fees=str(fees), outcomes=outcomes, synthetic=True,
                paper_order_authorized=False, broker_orders_transmitted=0)


class SyntheticReplay:
    """Dedicated test database. Immediate-or-cancel previews, no resting orders."""

    def __init__(self, path, master, day, key, capital):
        if type(capital) is not int or not 1 <= capital <= 10**9:
            raise ValueError("Whole rupees required")
        self.snapshot = parse_instruments(master, day, synthetic=True)
        if self.snapshot.resolve(key).kind not in ("CE", "PE"):
            raise MarketDataDenied("Options only")
        self.path, self.key, self.initial = path, key, capital
        self.pin = _digest(json.dumps(["kite-replay-v1", self.snapshot.sha256, str(day), key, capital]))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS replay_meta (id INTEGER PRIMARY KEY, pin TEXT, tip TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS replay_events (seq INTEGER PRIMARY KEY, eid TEXT UNIQUE, body TEXT)")
            db.execute("INSERT OR IGNORE INTO replay_meta VALUES (1,?,?)", (self.pin,self.pin))
        self.report()

    def append(self, eid, frame, received, decision, side, units, *, stop_paise=None,
               limit=None, bps=0):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", eid) or type(frame) is not bytes or len(frame) != 188:
            raise ValueError("Single full packet and bounded ID required")
        event = dict(id=eid, frame=frame.hex(), received=_aware(received).isoformat(),
                     decision=_aware(decision).isoformat(), side=side, units=units,
                     stop=stop_paise, limit=limit, bps=bps)
        return self._commit(json.dumps(event, sort_keys=True, allow_nan=False))

    def report(self):
        return self._commit(None)

    def _commit(self, new):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            meta = db.execute("SELECT pin,tip FROM replay_meta WHERE id=1").fetchone()
            tip, entries = self.pin, {}
            for seq, eid, body in db.execute("SELECT seq,eid,body FROM replay_events ORDER BY seq LIMIT 501"):
                if seq != len(entries)+1 or seq > 500 or json.loads(body)["id"] != eid:
                    raise MarketDataDenied("Invalid replay sequence")
                tip = _digest(tip + body)
                entries[eid] = body
            if meta != (self.pin, tip):
                raise MarketDataDenied("Replay identity or history mismatch")
            if new:
                eid = json.loads(new)["id"]
                if eid in entries and entries[eid] != new:
                    raise MarketDataDenied("Conflicting retry")
                if eid not in entries:
                    if len(entries) >= 500:
                        raise MarketDataDenied("Replay capacity reached")
                    entries[eid] = new
                    tip = _digest(tip + new)
                    db.execute("INSERT INTO replay_events VALUES (?,?,?)", (len(entries), eid, new))
                    db.execute("UPDATE replay_meta SET tip=? WHERE id=1", (tip,))
            report = _run(self.snapshot, self.key, self.initial, entries.values())
            return dict(report, tip=tip)
