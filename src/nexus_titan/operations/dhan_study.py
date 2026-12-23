"""Paired diagnostics on recorded paper entries. Never selects or applies a strategy."""
from collections import deque
from datetime import datetime, timedelta

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_strategy as s

FILTERS = ("cost", "depth", "trend", "combined")
EXITS = ("two", "four", "eight", "adaptive")


def proceeds(bid, units):
    price = bid - s.book.SLIP
    return price*units - s.book.fee("SELL", price, units)


def context(history, now, fill, quote):
    """Pre-entry information only. Look back to the last quote at or before each horizon."""
    n = fill["units"]
    cost = fill["price"]*n + fill["fee"] - proceeds(quote["bid"], n)
    changes = []
    for seconds in (5, 15):
        target = now-timedelta(seconds=seconds)
        prior = next((snap for time, snap in reversed(history) if time <= target), None)
        changes.append(None if prior is None else (quote["bid"]-prior["rows"][fill["leg"]]["bid"])*n)
    fast, slow = changes
    trend = None if None in changes else fast > 0 and slow > 0
    regime = ("UNKNOWN" if trend is None else "RISING" if trend else
              "FALLING" if fast < 0 and slow < 0 else "MIXED")
    depth = min(quote["buy_qty"], quote["sell_qty"]) >= 2*n
    # Past movement is a hurdle, not a prediction of future revenue.
    cost_ok = None if fast is None else fast >= cost
    combined = None if trend is None else cost_ok and trend and depth
    return dict(regime=regime, cost_paise=cost, change_paise=changes,
                filters=dict(cost=cost_ok, depth=depth, trend=trend, combined=combined))


def paired(rows):
    result = {}
    for name in FILTERS+EXITS:
        available = [(r["net"], r["alternatives"][name]) for r in rows
                     if r["alternatives"][name] is not None]
        result[name] = dict(pairs=len(available), excluded=len(rows)-len(available),
                            kept=sum(r["filters"].get(name, True) is True and
                                     r["alternatives"][name] is not None for r in rows),
                            base=sum(a for a,b in available), trial=sum(b for a,b in available))
    return result


class Study:
    def __init__(self):
        self.history = deque(maxlen=8192)
        self.rows = []
        self.active = None
        self.last = None
        self.waiting = None
        self.recoveries = self.interruptions = self.max_wait_ms = 0

    def event(self, snap, row):
        if snap is None:
            if row["action"].startswith("PAUSED_") and self.last and self.waiting is None:
                self.waiting = self.last
                self.interruptions += 1
            self.history.clear()
            self.active = None
            return
        now = datetime.fromisoformat(snap["received"])
        if self.waiting is not None:
            self.recoveries += 1
            self.max_wait_ms = max(self.max_wait_ms, (now-self.waiting)//timedelta(milliseconds=1))
            self.waiting = None
        if self.last and now-self.last > timedelta(seconds=5):
            self.history.clear()
            self.active = None
        self.last = now
        while self.history and now-self.history[0][0] > timedelta(seconds=20):
            self.history.popleft()
        fill = row["fill"]
        if fill and fill["side"] == "BUY":
            leg = fill["leg"]
            info = context(self.history, now, fill, snap["rows"][leg])
            info.update(leg=leg, alternatives=dict.fromkeys(EXITS), net=None)
            self.rows.append(info)
            self.active = dict(info=info, count=0, buy=fill, before=row["position"]["before"],
                               exit_next=False)
        elif self.active:
            a = self.active
            a["count"] += 1
            buy = a["buy"]
            q = snap["rows"][buy["leg"]]
            net = proceeds(q["bid"],buy["units"])-buy["units"]*buy["price"]-buy["fee"]
            forced = now.time() >= s.EXIT_AT or s.book.loss_stop(a["before"]+net,s.INITIAL,s.LOSS_LIMIT)
            values = a["info"]["alternatives"]
            for name, horizon in zip(EXITS,(2,4,8,8),strict=True):
                if values[name] is None and (forced or a["count"] >= horizon or
                                             (name == "adaptive" and a["exit_next"])):
                    values[name] = net
            # Signal decay may trigger a sale only on the following observation.
            a["exit_next"] = not row["votes"].get(buy["leg"],{}).get("candidate",False)
            if forced or a["count"] >= 8:
                self.active = None
        if fill and fill["side"] == "SELL":
            current = self.rows[-1]
            check(current["leg"] == fill["leg"] and current["net"] is None)
            current["net"] = fill["pnl"]
            if row["action"] != "GAP_EXIT":
                check(current["alternatives"]["four"] == fill["pnl"])
            for name, flag in current["filters"].items():
                current["alternatives"][name] = None if flag is None else fill["pnl"] if flag else 0
        self.history.append((now,snap))

    def finish(self, final):
        check(len(self.rows) == final["closed"] and sum(r["net"] for r in self.rows) == final["net"])
        return dict(entries=self.rows, paired=paired(self.rows), pause_groups=self.interruptions,
                    resumed=self.recoveries, longest_resumed_interval_ms=self.max_wait_ms,
                    promotion=False, weights_changed=False)
