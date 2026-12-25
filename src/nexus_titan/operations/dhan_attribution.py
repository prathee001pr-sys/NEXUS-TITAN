"""Read-only diagnostics for replayed paper sessions. Monetary amounts in paise."""
from datetime import datetime
from zlib import crc32

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations import dhan_strategy as s

EXITS = ("HOLD_LIMIT", "GAP_EXIT", "LOSS_LIMIT", "TIME_EXIT")


def stamp(snap):
    return datetime.fromisoformat(snap["received"])


class Attribution:
    def __init__(self):
        self.opened = self.previous = None
        self.trades = []
        self.vetoes = {}
        self.intervals = self.long_intervals = self.max_ms = 0
        self.previous_quote = None

    def event(self, snap, row):
        if not snap:
            self.previous = None
            return
        now = stamp(snap)
        if self.previous_quote:
            delta = now-self.previous_quote
            self.intervals += 1
            self.long_intervals += delta.total_seconds() > 5
            self.max_ms = max(self.max_ms, int(delta.total_seconds()*1000))
        self.previous_quote = now
        action = row["action"]
        if action in ("VETO_QUOTE", "VETO_RISK"):
            old, prior = self.previous
            leg = prior["pending"]
            q = snap["rows"][leg]
            reasons = []
            if not s.liquid(q):
                reasons.append("SPREAD")
            if q["traded"] <= old["received"]:
                reasons.append("TRADE_TIME")
            if q["bid"] < old["rows"][leg]["bid"]:
                reasons.append("BID_DOWN")
            if not row["votes"][leg]["candidate"]:
                reasons.append("SIGNAL_LOST")
            if action == "VETO_RISK":
                check(not reasons)
                n = q["lot"]
                buy, sell = q["ask"]+s.book.SLIP, q["bid"]-s.book.SLIP
                debit = n*buy+s.book.fee("BUY", buy, n)
                mark = prior["cash"]-debit+n*sell-s.book.fee("SELL", sell, n)
                if debit > min(prior["cash"], s.MAX_DEBIT):
                    reasons.append("DEBIT_CAP")
                if s.book.loss_stop(mark, s.INITIAL, s.LOSS_LIMIT):
                    reasons.append("LOSS_LIMIT")
            check(bool(reasons))
            key = leg+" "+"+".join(reasons)
            self.vetoes[key] = self.vetoes.get(key, 0)+1
        self.previous = snap, row
        fill = row["fill"]
        if not fill:
            return
        leg, units = fill["leg"], fill["units"]
        if fill["side"] == "BUY":
            check(self.opened is None and action == "ENTRY")
            self.opened = snap, fill
            return
        entry, buy = self.opened
        check(fill["side"] == "SELL" and buy["leg"] == leg and buy["units"] == units)
        fees = buy["fee"]+fill["fee"]
        gross = (fill["price"]-buy["price"])*units
        spread = (entry["rows"][leg]["ask"]-entry["rows"][leg]["bid"])*units
        movement = (snap["rows"][leg]["bid"]-entry["rows"][leg]["bid"])*units
        slip = 2*s.book.SLIP*units
        check(movement-spread-slip == gross and gross-fees == fill["pnl"])
        reason = action if action != "EXIT" else "TIME_EXIT" if now.time() >= s.EXIT_AT else "HOLD_LIMIT"
        check(reason in EXITS)
        self.trades.append(dict(leg=leg, units=units, start=stamp(entry).strftime("%H%M%S"),
                                end=now.strftime("%H%M%S"), reason=reason, buy=buy["price"],
                                sell=fill["price"], spread=spread, movement=movement, slip=slip,
                                gross=gross, fees=fees, net=fill["pnl"]))
        self.opened = None

    def finish(self, final, vetoes):
        check(self.opened is None and len(self.trades) == final["closed"])
        check(sum(self.vetoes.values()) == vetoes)
        totals = {k: sum(t[k] for t in self.trades)
                  for k in ("movement", "spread", "slip", "gross", "fees", "net")}
        check(all(totals[k] == final[k] for k in ("fees", "net")))
        return dict(trades=self.trades, totals=totals, vetoes=self.vetoes,
                    intervals=self.intervals, over_5s=self.long_intervals, longest_ms=self.max_ms,
                    positive_before_fees=sum(t["gross"] > 0 for t in self.trades),
                    erased_by_fees=sum(t["gross"] > 0 >= t["net"] for t in self.trades))


def mobile(summary, audit):
    fields = ["T281", summary]
    for t in audit["trades"]:
        fields.append(",".join(map(str, [s.book.LEGS.index(t["leg"]), t["start"], t["end"],
                                        t["units"], t["buy"], t["sell"], t["spread"],
                                        t["fees"], EXITS.index(t["reason"])])))
    body = "~".join(fields)
    return f"{body}~{crc32(body.encode()):08x}"
