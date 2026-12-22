"""Deterministic, long-only option simulation. All monetary fields in paise."""
from datetime import datetime, time, timedelta

from nexus_titan.intelligence.consensus import ConsensusEngine, Decision, SignalProposal
from nexus_titan.intelligence.market_state import MarketStateBuilder
from nexus_titan.operations import dhan_shadow as book
from nexus_titan.operations.dhan_monitor import INITIAL, LOSS_LIMIT
from nexus_titan.data.dhan_readonly import check

ROLES = ("premium", "depth")
ENTRY_END = time(15, 20)
EXIT_AT = time(15, 24)
MAX_TRADES = 5
MAX_DEBIT = INITIAL // 4


def signal(history, leg):
    rows = [snap["rows"][leg] for snap in history]
    q = rows[-1]
    mids = [(row["bid"]+row["ask"])/2 for row in rows]
    rising = mids[2] > mids[1] > mids[0] and (mids[2]-mids[0])*1000 >= mids[0]*3
    imbalance = q["buy_qty"]*2 >= q["sell_qty"]*3
    flags = {"premium": rising, "depth": imbalance}
    state = MarketStateBuilder(max_age_seconds=5).build(
        exchange="NSE_FNO", symbol=leg, interval="3-observations",
        event_time=datetime.fromisoformat(q["traded"]), ingest_time=datetime.fromisoformat(history[-1]["received"]),
        price_volume=dict(open=mids[0], high=max(mids), low=min(mids), close=mids[-1],
                          volume=q["volume"]-rows[0]["volume"]),
        regime={"rising": rising}, options_flow={"bid_size": q["buy_qty"], "ask_size": q["sell_qty"]},
        context={"simulation": True}, provenance={"source_id": "DHAN_FULL"})
    proposals = [SignalProposal(role, "BUY" if flags[role] else "HOLD", role+" threshold",
                                leg+"/"+role+"/"+q["traded"], "fresh observation required") for role in ROLES]
    decision = ConsensusEngine().evaluate(state, proposals, expected_roles=ROLES)
    return dict(flags, candidate=decision.decision == Decision.TRADE_CANDIDATE and decision.action == "BUY")


def liquid(q):
    return (q["ask"]-q["bid"])*1000 <= q["ask"]*3


class Simulation:
    def __init__(self):
        self.history = []
        self.last = None
        self.position = self.pending = None
        self.cash = self.equity = INITIAL
        self.fees = self.closed = self.count = 0
        self.halted = False
        self.cooldown = None
        self.force_exit = False
        self.votes = {}
        self.scores = {r: dict(calls=0, higher=0) for r in ROLES}
        self.fill = None

    def pause(self):
        self.history.clear()
        self.pending = None
        self.votes = {}
        self.fill = None
        self.force_exit = self.position is not None
        self.equity = None if self.position else self.cash

    def summary(self, action):
        return dict(action=action, samples=self.count, cash=self.cash, equity=self.equity,
                    net=None if self.equity is None else self.equity-INITIAL,
                    fees=self.fees, closed=self.closed, position=self.position, pending=self.pending,
                    votes=self.votes, scores={k: dict(v) for k, v in self.scores.items()},
                    fill=self.fill, halted=self.halted, broker_orders_transmitted=0,
                    live_trading_authorized=False, strategy_promotion_authorized=False,
                    simulation_only=True, as_of=self.last["received"] if self.last else None)

    def step(self, snap):
        check(not self.halted)
        now = book.validate(snap)
        rows = snap["rows"]
        if self.last:
            old = datetime.fromisoformat(self.last["received"])
            check(now > old and now.date() == old.date())
            if now-old > timedelta(seconds=5):
                self.pause()
            for leg in book.LEGS:
                a, b = self.last["rows"][leg], rows[leg]
                check(all(a[k] == b[k] for k in ("token", "lot", "strike", "expiry")))
                check(b["traded"] > a["traded"] and b["volume"] > a["volume"])
                for role in ROLES:
                    if self.votes.get(leg, {}).get(role):
                        self.scores[role]["calls"] += 1
                        self.scores[role]["higher"] += int(b["bid"] > a["bid"])
        self.count += 1
        self.fill = None
        self.last = snap
        self.history = (self.history+[snap])[-3:]
        self.votes = {k: signal(self.history, k) for k in book.LEGS} if len(self.history) == 3 else {}
        if self.position:
            pos = self.position
            q = rows[pos["leg"]]
            units = pos["units"]
            px = q["bid"]-book.SLIP
            fee = book.fee("SELL", px, units)
            self.equity = self.cash + units*px-fee
            self.halted = book.loss_stop(self.equity, INITIAL, LOSS_LIMIT)
            if self.halted or self.force_exit or now.time() >= EXIT_AT or self.count-pos["sample"] >= 4:
                self.cash = self.equity
                self.fees += fee
                self.closed += 1
                self.fill = dict(side="SELL", leg=pos["leg"], price=px, units=units, fee=fee,
                                 pnl=self.cash-pos["before"])
                self.position = None
                self.cooldown = now+timedelta(seconds=60)
                action = "GAP_EXIT" if self.force_exit else "EXIT"
                self.force_exit = False
                return self.summary("LOSS_LIMIT" if self.halted else action)
            return self.summary("MARK")
        if now.time() >= ENTRY_END or self.closed >= MAX_TRADES or (self.cooldown and now < self.cooldown):
            self.pending = None
            return self.summary("ENTRY_LOCKED")
        if self.pending:
            leg = self.pending
            self.pending = None
            q = rows[leg]
            previous = self.history[-2]
            if (not liquid(q) or q["traded"] <= previous["received"]
                    or q["bid"] < previous["rows"][leg]["bid"] or not self.votes[leg]["candidate"]):
                return self.summary("VETO_QUOTE")
            units = q["lot"]
            px = q["ask"]+book.SLIP
            fee = book.fee("BUY", px, units)
            debit = units*px+fee
            sell = q["bid"]-book.SLIP
            marked = self.cash-debit+units*sell-book.fee("SELL", sell, units)
            if debit > min(self.cash, MAX_DEBIT) or book.loss_stop(marked, INITIAL, LOSS_LIMIT):
                return self.summary("VETO_RISK")
            self.position = dict(leg=leg, units=units, price=px, sample=self.count, before=self.cash,
                                 token=q["token"], expiry=q["expiry"], strike=q["strike"])
            self.cash -= debit
            self.fees += fee
            self.equity = marked
            self.fill = dict(side="BUY", leg=leg, units=units, price=px, fee=fee)
            return self.summary("ENTRY")
        candidates = [k for k, vote in self.votes.items() if vote["candidate"] and liquid(rows[k])]
        if len(candidates) == 1:
            self.pending = candidates[0]
            return self.summary("CANDIDATE")
        return self.summary("WAIT")
