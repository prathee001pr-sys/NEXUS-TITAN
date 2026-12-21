"""One-day, long-only synthetic options portfolio. No execution permissions.

A signal uses the current sample. Entry and triggered exits consume subsequent
quotes only. A partially filled entry cancels its remainder. Triggered exits
remain pending until closed. Dedicated offline test databases only.
"""
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
import re
import sqlite3

from nexus_titan.data.kite_readonly import MarketDataDenied, parse_instruments, _aware
from nexus_titan.data.kite_stream import decode_full
from nexus_titan.intelligence.consensus import SignalProposal
from nexus_titan.intelligence.market_state import MarketStateBuilder
from nexus_titan.intelligence.pipeline import TradingIntelligencePipeline, RiskRequest, PipelineStatus
from nexus_titan.operations.kite_paper_preview import preview_option_fill

ROLES = ("trend", "liquidity")
FRESH = timedelta(seconds=5)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def require(ok, message):
    if not ok:
        raise MarketDataDenied(message)


class _Book:
    def __init__(self, master, initial):
        self.master = master
        self.initial = self.cash = self.peak = Decimal(initial)
        self.realized = self.fees = self.drawdown = Decimal(0)
        self.positions, self.pending, self.last = {}, {}, {}
        self.history = []
        self.closed = []
        self.losses = 0
        self.paused = False
        self.now = None
        self.pipeline = TradingIntelligencePipeline(expected_roles=ROLES)

    def mark(self):
        value = self.cash
        for k, pos in self.positions.items():
            quote = self.last[k].quote
            if self.now - quote.source_time > FRESH:
                return None
            value += quote.bid * pos["qty"]
        self.peak = max(self.peak, value)
        self.drawdown = max(self.drawdown, (self.peak-value)*100/self.peak)
        return value

    def risk(self, t, order, price):
        equity = self.mark()
        if equity is None or equity <= 0 or self.paused:
            return "STALE_OR_PAUSED"
        q = t.quote
        c = q.contract
        px = float(t.last)
        state = MarketStateBuilder(max_age_seconds=5).build(
            exchange="NFO", symbol=c.underlying, interval="tick",
            event_time=q.source_time, ingest_time=q.received_time,
            price_volume=dict(open=px, high=px, low=px, close=px, volume=t.volume),
            regime={"fixture": order["regime"]},
            options_flow=dict(bid_qty=q.bid_qty, ask_qty=q.ask_qty),
            context=dict(contract=c.key, synthetic=True),
            provenance=dict(source_id=q.payload_sha256, master=self.master.sha256))
        exposure = sum(max(p["basis"], p["qty"]*self.last[k].quote.bid)
                       for k,p in self.positions.items())
        request = RiskRequest(float(equity), float(price), order["stop"]/100, c.underlying,
                              "BUY", c.lot_size, float(c.tick_size), float(exposure),
                              len(self.positions), float(max(0,-self.realized)*100/self.initial),
                              self.losses, current_drawdown_pct=float((self.peak-equity)*100/self.peak))
        proposals = [SignalProposal(**x) for x in order["votes"]]
        result = self.pipeline.evaluate(state, proposals, request)
        if result.status != PipelineStatus.SHADOW_CANDIDATE:
            return result.status.value
        if result.risk_quantity < order["units"] or result.risk_approved is not True:
            return "SIZE_VETO"
        return None

    def signal(self, t, event):
        q = t.quote
        c = q.contract
        k = c.key
        order = event["order"]
        require(k not in self.pending and k not in self.positions, "Contract occupied")
        require(type(order["units"]) is int and 0 < order["units"] <= 10**6
                and order["units"] % c.lot_size == 0, "Invalid lots")
        require(all(type(order[n]) is int and 0 < order[n] <= 10**10
                    and not (Decimal(order[n])/100 % c.tick_size)
                    for n in ("stop","target","limit")), "Invalid bracket ticks")
        require(order["stop"] < q.bid*100 < order["target"] and
                order["stop"] < order["limit"] < order["target"], "Invalid bracket")
        trail, partial = order.get("trail", 0), order.get("partial", 0)
        require(type(trail) is int and 0 <= trail < order["limit"] and
                Decimal(trail)/100 % c.tick_size == 0, "Invalid trailing distance")
        require(type(partial) is int and 0 <= partial < order["units"] and
                partial % c.lot_size == 0 and (not partial or trail), "Invalid scale out")
        denied = self.risk(t, order, q.ask)
        if denied:
            return denied
        self.pending[k] = dict(order, at=self.now, id=event["id"])
        return "PENDING"

    def enter(self, t):
        q = t.quote
        k = q.contract.key
        o = self.pending[k]
        if self.now-o["at"] > FRESH or q.bid*100 <= o["stop"] or q.ask*100 >= o["target"]:
            del self.pending[k]
            return "EXPIRED"
        if q.source_time <= o["at"]:
            return "WAIT"
        fill = preview_option_fill(q, side="BUY", units=o["units"], decision_time=o["at"],
                                   review_time=self.now, limit_price=Decimal(o["limit"])/100,
                                   slippage_bps=o["bps"])
        if not fill.units:
            return "WAIT"
        del self.pending[k]
        veto = self.risk(t, o, fill.estimated_price)
        if veto:
            return veto
        debit = fill.units*fill.estimated_price + fill.indicative_cost
        if debit > self.cash:
            return "CASH_VETO"
        self.cash -= debit
        self.fees += fill.indicative_cost
        self.positions[k] = dict(qty=fill.units, basis=debit, stop=o["stop"], target=o["target"],
                                 bps=o["bps"], id=o["id"], trigger=None, pnl=Decimal(0),
                                 revision=o["revision"], regime=o["regime"], entry=str(fill.estimated_price),
                                 entry_time=self.now.isoformat(), units=fill.units, fees=fill.indicative_cost,
                                 trail=o.get("trail",0), partial=o.get("partial",0), scaled=0,
                                 initial_stop=o["stop"], fills=[], evidence=digest(json.dumps(o["votes"],sort_keys=True)))
        return "OPEN" if fill.units == o["units"] else "PARTIAL_CANCEL_REMAINDER"

    def manage(self, t):
        q = t.quote
        k = q.contract.key
        p = self.positions[k]
        if p["trail"]:
            p["stop"] = max(p["stop"], int(q.bid*100)-p["trail"])
        if p["trigger"] == "SCALE" and q.bid*100 <= p["stop"]:
            p.update(trigger="STOP", at=self.now)
            return "STOP_TRIGGER"
        if not p["trigger"]:
            reason = ("STOP" if q.bid*100 <= p["stop"] else
                      "TARGET" if not p["scaled"] and q.bid*100 >= p["target"] else None)
            if reason == "TARGET" and 0 < p["partial"] < p["qty"]:
                reason = "SCALE"
            if not reason:
                return "MARK"
            p.update(trigger=reason, at=self.now)
            return reason + "_TRIGGER"
        if q.source_time <= p["at"]:
            return "WAIT_EXIT"
        wanted = p["partial"]-p["scaled"] if p["trigger"] == "SCALE" else p["qty"]
        fill = preview_option_fill(q, side="SELL", units=wanted, decision_time=p["at"],
                                   review_time=self.now, slippage_bps=p["bps"])
        if not fill.units:
            return "WAIT_EXIT"
        basis = p["basis"] if fill.units == p["qty"] else (
            p["basis"]*fill.units/p["qty"]).quantize(Decimal(".01"))
        credit = fill.units*fill.estimated_price - fill.indicative_cost
        require(self.cash+credit >= 0, "Negative synthetic cash")
        self.cash += credit
        self.fees += fill.indicative_cost
        self.realized += credit-basis
        p["pnl"] += credit-basis
        p["fees"] += fill.indicative_cost
        p["qty"] -= fill.units
        p["basis"] -= basis
        p["fills"].append(dict(reason=p["trigger"], units=fill.units, fee=str(fill.indicative_cost),
                               price=str(fill.estimated_price), at=self.now.isoformat(), quote=q.payload_sha256))
        if p["trigger"] == "SCALE":
            p["scaled"] += fill.units
            if p["scaled"] == p["partial"]:
                p["trigger"] = None
                return "SCALED_OUT"
        if p["qty"]:
            return "PARTIAL_EXIT"
        self.losses = self.losses+1 if p["pnl"] < 0 else 0
        self.closed.append(dict(origin=p["id"], contract=k, units=p["units"],
                                revision=p["revision"], regime=p["regime"], entry=p["entry"],
                                opened=p["entry_time"], closed=self.now.isoformat(),
                                exit_reason=p["trigger"], fills=p["fills"], evidence=p["evidence"],
                                initial_stop=p["initial_stop"], trailing_distance=p["trail"],
                                partial_units=p["partial"], target=p["target"], fees=str(p["fees"]), net=str(p["pnl"])))
        del self.positions[k]
        return p["trigger"] + "_CLOSED"

    def apply(self, e):
        now = _aware(datetime.fromisoformat(e["received"]))
        require(now.date() == self.master.date and (self.now is None or now >= self.now),
                "Wrong session or time reversal")
        self.now = now
        expired = sorted(k for k,o in self.pending.items() if now-o["at"] > FRESH)
        for k in expired:
            del self.pending[k]
        key = e.get("key")
        if e["kind"] == "pause":
            self.paused = True
            self.pending.clear()
            status = "ENTRIES_LOCKED"
        elif e["kind"] == "cancel":
            require(key in self.pending and self.pending[key]["id"] == e["parent"], "Stale cancellation")
            del self.pending[key]
            status = "CANCELLED"
        else:
            t, = decode_full(bytes.fromhex(e["frame"]), self.master, now)
            q = t.quote
            key = q.contract.key
            require(q.contract.kind in ("CE","PE") and q.contract.underlying in ("NIFTY","BANKNIFTY"),
                    "Unsupported contract")
            old = self.last.get(key)
            require(not old or (old.quote.source_time < q.source_time and old.volume <= t.volume
                                 and old.traded <= t.traded), "Repeated or reversed tick")
            self.last[key] = t
            self.mark()
            if e["order"] is not None:
                status = self.signal(t,e)
            elif key in self.positions:
                status = self.manage(t)
            elif key in self.pending:
                status = self.enter(t)
            else:
                status = "EXPIRED" if key in expired else "MARK"
        require(self.cash + sum(p["basis"] for p in self.positions.values()) == self.initial+self.realized,
                "Reconciliation failed")
        equity = self.mark()
        self.history.append(dict(id=e["id"], key=key, status=status, expired=expired, cash=str(self.cash),
                                 realized=str(self.realized), fees=str(self.fees),
                                 equity=None if equity is None else str(equity)))

    def report(self):
        equity = self.mark()
        scores = {}
        for rev in sorted({row["revision"] for row in self.closed}):
            trades = [Decimal(row["net"]) for row in self.closed if row["revision"] == rev]
            gains = sum((n for n in trades if n > 0), Decimal(0))
            losses = -sum((n for n in trades if n < 0), Decimal(0))
            scores[rev] = dict(count=len(trades), wins=sum(n>0 for n in trades),
                               losses=sum(n<0 for n in trades), net=str(sum(trades)),
                               expectancy=str(sum(trades)/len(trades)),
                               profit_factor=str(gains/losses) if losses else None)
        return dict(synthetic=True, broker_orders_transmitted=0,
                    strategy_scores=scores, closed=self.closed, paper_order_authorized=False,
                    strategy_promotion_authorized=False, paused=self.paused,
                    cash=str(self.cash), fees=str(self.fees), realized=str(self.realized),
                    equity=None if equity is None else str(equity),
                    unrealized=None if equity is None else str(equity-self.initial-self.realized),
                    max_observed_drawdown_pct=str(self.drawdown),
                    pending={k:o["id"] for k,o in self.pending.items() if self.now-o["at"] <= FRESH},
                    positions={k:dict(units=p["qty"], basis=str(p["basis"]), trigger=p["trigger"],
                                      origin=p["id"], stop=p["stop"], scaled=p["scaled"]) for k,p in self.positions.items()},
                    history=self.history)


class SyntheticPortfolio:
    """Bounded local replay. Every append reconstructs shared cash under one SQLite lock."""

    _schema = "portfolio-v1"
    _book = _Book

    def __init__(self, path, master, day, capital):
        require(type(capital) is int and 1 <= capital <= 10**9, "Invalid capital")
        self.master = parse_instruments(master, day, synthetic=True)
        self.path, self.capital = path, capital
        self.pin = digest(json.dumps([self._schema,self.master.sha256,str(day),capital]))
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS portfolio_head (id INTEGER PRIMARY KEY, tip TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS portfolio_log (seq INTEGER PRIMARY KEY, body TEXT)")
            db.execute("INSERT OR IGNORE INTO portfolio_head VALUES (1,?)",(self.pin,))
        self.report()

    def tick(self, eid, received, frame, *, votes=None, units=None, stop=None,
             target=None, limit=None, bps=0, regime=None, revision=None, trail=0, partial=0):
        require(type(frame) is bytes and len(frame)==188, "Single full packet required")
        require(type(trail) is int and type(partial) is int and
                (votes is not None or (trail == partial == 0)), "Invalid exit settings")
        order = None
        if votes is not None:
            require(type(votes) in (tuple,list) and len(votes)<=8 and
                    all(type(v) is SignalProposal for v in votes), "Invalid proposal batch")
            require(type(bps) is int and 0 <= bps <= 100 and type(regime) is str and
                    regime in ("trend","range","volatile") and type(revision) is str and
                    re.fullmatch("[a-f0-9]{64}",revision), "Missing strategy provenance")
            order = dict(votes=[asdict(v) for v in votes], units=units, stop=stop, target=target,
                         limit=limit,bps=bps,regime=regime,revision=revision)
            if trail or partial:
                order.update(trail=trail, partial=partial)
        return self._event(eid,received,kind="tick",frame=frame.hex(),order=order)

    def cancel(self,eid,received,key,parent):
        return self._event(eid,received,kind="cancel",key=key,parent=parent)

    def pause(self,eid,received):
        return self._event(eid,received,kind="pause")

    def _event(self,eid,received,**fields):
        require(type(eid) is str and re.fullmatch("[a-zA-Z0-9_-]{1,64}",eid), "Bad event id")
        raw = json.dumps(dict(id=eid,received=_aware(received).isoformat(),**fields),
                         sort_keys=True,allow_nan=False)
        require(len(raw)<=32768, "Event too large")
        return self._commit(raw)

    def report(self):
        return self._commit(None)

    def _commit(self,new):
        with closing(sqlite3.connect(self.path,timeout=20)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            tip, items = self.pin, {}
            for seq, body in db.execute("SELECT seq,body FROM portfolio_log ORDER BY seq LIMIT 501"):
                eid = json.loads(body)["id"]
                require(seq==len(items)+1 and seq<=500 and eid not in items,"Invalid sequence")
                items[eid] = body
                tip = digest(tip+body)
            require(db.execute("SELECT tip FROM portfolio_head WHERE id=1").fetchone()==(tip,),
                    "Portfolio history or configuration mismatch")
            if new:
                eid = json.loads(new)["id"]
                require(eid not in items or items[eid]==new, "Retry conflict")
                if eid not in items:
                    require(len(items)<500,"Session capacity reached")
                    items[eid] = new
                    tip = digest(tip+new)
                    db.execute("INSERT INTO portfolio_log VALUES (?,?)",(len(items),new))
                    db.execute("UPDATE portfolio_head SET tip=? WHERE id=1",(tip,))
            book = self._book(self.master,self.capital)
            for body in items.values():
                book.apply(json.loads(body))
            return dict(book.report(),tip=tip)
