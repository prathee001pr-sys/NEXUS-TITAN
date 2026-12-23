"""Offline chronological paper comparisons. Inputs must have passed full replay."""
from collections import deque
from datetime import datetime, timedelta
from zlib import crc32

from nexus_titan.operations import dhan_strategy as s
from nexus_titan.operations import dhan_exit_lab as lab
from nexus_titan.operations.dhan_study import context
from nexus_titan.data.dhan_readonly import check

# Entry filter, holding cap, decay exit, extra slippage per unit per side.
RULES = {
    "reference": (None, 4, False, 0),
    "early": (None, 2, False, 0),
    "adaptive": (None, 8, True, 0),
    "cost": ("cost", 4, False, 0),
    "combined": ("combined", 4, False, 0),
    "joint": ("combined", 8, True, 0),
    "reference_stress": (None, 4, False, 5),
    "joint_stress": ("combined", 8, True, 5),
}


class Account:
    def __init__(self, name):
        self.name = name
        self.paths = []
        if name in lab.EXPERIMENTS:
            self.filter = "combined" if name=="selective" else None
            self.limit, self.adaptive = 8, False
            self.extra = 5 if name=="protect_stress" else 0
        else:
            self.filter, self.limit, self.adaptive, self.extra = RULES[name]
        self.cash = self.peak = self.equity = s.INITIAL
        self.fees = self.dd = self.rejected = self.missing = 0
        self.pending = self.position = self.cooldown = None
        self.halted = self.invalid = self.gap = self.decay = False
        self.trades = []

    def pause(self):
        self.pending = None
        self.gap = bool(self.position)

    def mark(self, equity):
        self.equity = equity
        self.peak = max(self.peak, equity)
        self.dd = max(self.dd, self.peak-equity)

    def step(self, now, snap, votes, history, index):
        if self.halted or self.invalid or self.name=="flat":
            return
        rows = snap["rows"]
        if self.position:
            leg, n, opened, before = self.position
            sell = rows[leg]["bid"]-s.book.SLIP-self.extra
            if sell <= 0:
                self.invalid = True
                return
            fee = s.book.fee("SELL", sell, n)
            self.mark(self.cash+n*sell-fee)
            net = self.equity-before
            self.path.observe(net,rows[leg]["bid"])
            self.halted = s.book.loss_stop(self.equity, s.INITIAL, s.LOSS_LIMIT)
            if (self.halted or self.gap or now.time() >= s.EXIT_AT or
                    index-opened >= self.limit or self.decay or self.path.trigger):
                reason = ("LOSS" if self.halted else "GAP" if self.gap else
                          "CUTOFF" if now.time()>=s.EXIT_AT else self.path.trigger or
                          ("DECAY" if self.decay else "CAP"))
                self.paths.append(dict(entry=opened,exit=index,leg=leg,net=net,
                                       mfe=self.path.best,mae=self.path.worst,reason=reason,
                                       score=self.path.score,band=self.path.band))
                self.cash = self.equity
                self.fees += fee
                self.trades.append((opened,index,leg,self.cash-before))
                self.position = None
                self.gap = self.decay = False
                self.cooldown = now+timedelta(seconds=60)
            else:
                # A decision at this observation is executable only on a later quote.
                self.path.trigger = self.path.signal(self.name,net)
                self.decay = self.adaptive and not votes.get(leg,{}).get("candidate",False)
            return
        if (now.time() >= s.ENTRY_END or len(self.trades) >= s.MAX_TRADES or
                (self.cooldown and now < self.cooldown)):
            self.pending = None
            return
        if not self.pending:
            choices = [k for k,v in votes.items() if v["candidate"] and s.liquid(rows[k])]
            self.pending = choices[0] if len(choices)==1 else None
            return
        leg, self.pending = self.pending, None
        q = rows[leg]
        previous = history[-1][1]
        if (not s.liquid(q) or q["traded"] <= previous["received"] or
                q["bid"] < previous["rows"][leg]["bid"] or not votes[leg]["candidate"]):
            return
        n = q["lot"]
        buy = q["ask"]+s.book.SLIP+self.extra
        sell = q["bid"]-s.book.SLIP-self.extra
        if sell <= 0:
            self.invalid = True
            return
        fee = s.book.fee("BUY",buy,n)
        debit = n*buy+fee
        equity = self.cash-debit+n*sell-s.book.fee("SELL",sell,n)
        if debit > min(s.MAX_DEBIT,self.cash) or s.book.loss_stop(equity,s.INITIAL,s.LOSS_LIMIT):
            return
        if self.filter:
            fill = dict(leg=leg,units=n,price=buy,fee=fee)
            info = context(history,now,fill,q)
            flag = info["filters"][self.filter]
            if flag is None:
                self.missing += 1
                return
            # Include extra exit slippage and the fee recomputed at that price.
            if not flag or info["change_paise"][0] < self.cash-equity:
                self.rejected += 1
                return
        self.path = lab.Path(history,now,dict(leg=leg,units=n,price=buy,fee=fee),q,equity-self.cash)
        self.position = (leg,n,index,self.cash)
        self.cash -= debit
        self.fees += fee
        self.mark(equity)

    def result(self):
        valid = not self.invalid and self.position is None
        closed = len(self.trades)
        net = self.cash-s.INITIAL if valid else None
        if valid:
            check(net == sum(t[3] for t in self.trades))
        return dict(closed=closed, wins=sum(t[3]>0 for t in self.trades),
                    net=net, fees=self.fees, drawdown=self.dd, missing=self.missing,
                    rejected=self.rejected, halted=self.halted, valid=valid,
                    mean_paise=round(net/closed,2) if valid and closed else None)


class Replay:
    def __init__(self):
        self.accounts = {name:Account(name) for name in (*RULES,*lab.EXPERIMENTS)}
        self.index = 0
        self.history = deque(maxlen=8192)

    def event(self, snap, row):
        now = datetime.fromisoformat(snap["received"]) if snap else None
        if not snap or (self.history and now-self.history[-1][0] > timedelta(seconds=5)):
            self.history.clear()
            for account in self.accounts.values():
                account.pause()
            if not snap:
                return
        self.index += 1
        while self.history and now-self.history[0][0] > timedelta(seconds=20):
            self.history.popleft()
        for account in self.accounts.values():
            account.step(now,snap,row["votes"],self.history,self.index)
        a = self.accounts["reference"]
        check((a.cash,a.equity,a.fees,a.pending,len(a.trades),a.halted) ==
              (row["cash"],row["equity"],row["fees"],row["pending"],row["closed"],row["halted"]))
        check((a.position[0] if a.position else None) == (row["position"] or {}).get("leg"))
        self.history.append((now,snap))

    def finish(self, final, drawdown):
        rows = lab.classify(self.accounts)
        ref = rows["reference"]
        check(ref["valid"] and ref["net"]==final["net"] and ref["drawdown"]==drawdown)
        return rows


def receipt(row):
    fields = ["T283",datetime.fromisoformat(row["as_of"]).strftime("%Y%m%d%H%M%S"),
              row["action"], str(row["samples"])]
    for name in RULES:
        r = row["portfolios"][name]
        fields.append(",".join(str(r[k]) for k in ("closed","wins","net","fees","drawdown",
                      "missing","rejected"))+","+str(int(r["halted"])) if r["valid"] else "X")
    body = "~".join(fields)
    return f"{body}~{crc32(body.encode()):08x}"


def summary(days):
    """Compare on common eligible dates only. Daily budgets reset independently."""
    shared = [r for r in days if all(r["portfolios"][k]["valid"] for k in RULES)]
    totals = {}
    for name in RULES:
        rows = [r["portfolios"][name] for r in shared]
        totals[name] = dict(net=sum(t["net"] for t in rows), trades=sum(t["closed"] for t in rows),
                            days_with_trades=sum(bool(t["closed"]) for t in rows))
    risk = [r for r in days if all(r["portfolios"][k]["valid"] for k in lab.REPORT)]
    risk_totals = {k:dict(net=sum(r["portfolios"][k]["net"] for r in risk),
                          trades=sum(r["portfolios"][k]["closed"] for r in risk)) for k in lab.REPORT}
    return dict(risk_days=len(risk),risk_totals=risk_totals,common=len(shared),excluded=len(days)-len(shared),totals=totals,promotion=False)


def display(latest,history):
    print("TITAN 283 | independent daily accounts | research only")
    print("Reference matched every quote | INR after simulated costs")
    for name in RULES:
        r = latest["portfolios"][name]
        if not r["valid"]:
            print(name,"UNRESOLVED | excluded")
            continue
        mean = "N/A" if not r["closed"] else f"{r['mean_paise']/100:.2f}"
        print(name,r["closed"],"trades",r["wins"],"wins",
              f"net={r['net']/100:.2f} fees={r['fees']/100:.2f} maxDD={r['drawdown']/100:.2f}",
              "avg",mean,"missing",r["missing"],"filtered",r["rejected"],"halt",int(r["halted"]))
    print("Eligible history | common days",history["common"],"excluded",history["excluded"])
    if history["common"]>1:
        for name,r in history["totals"].items():
            print(name,r["trades"],"trades",r["days_with_trades"],"active days",f"net={r['net']/100:.2f}")
    print("No strategy promotion | copy only T283 for Android")
    print(receipt(latest))
    lab.display(latest,history)
