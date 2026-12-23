"""Predefined offline sensitivities, all money in paise. No live execution."""
from statistics import median
from zlib import crc32

from nexus_titan.data.dhan_readonly import check
from nexus_titan.operations.dhan_study import context

EXPERIMENTS = ("hold8", "volatility", "trail", "breakeven", "reversal", "protect",
               "selective", "protect_stress", "flat")
REPORT = ("reference", "joint", *EXPERIMENTS)


class Path:
    def __init__(self, history, now, fill, quote, initial_net):
        n = fill["units"]
        bids = [snap["rows"][fill["leg"]]["bid"] for _,snap in list(history)[-6:]]
        bids.append(quote["bid"])
        steps = [abs(b-a)*n for a,b in zip(bids,bids[1:])]
        self.band = max(n*10, int(2*median(steps)) if steps else 0)
        self.floor = initial_net-self.band
        self.bid = bids[-1]
        self.down = 0
        self.best = max(0,initial_net)
        self.worst = min(0,initial_net)
        self.trigger = None
        info = context(history,now,fill,quote)
        flags = info["filters"]
        self.score = None if flags["trend"] is None else sum(
            int(flags[k]) for k in ("depth","trend","cost"))

    def observe(self, net, bid):
        self.best = max(self.best,net)
        self.worst = min(self.worst,net)
        self.down = self.down+1 if bid<self.bid else 0
        self.bid = bid

    def signal(self, policy, net):
        all_rules = policy in ("protect","selective","protect_stress")
        if (all_rules or policy=="volatility") and net<=self.floor:
            return "VOL"
        if (all_rules or policy=="breakeven") and self.best>=self.band and net<=0:
            return "BE"
        if (all_rules or policy=="trail") and self.best>=self.band and self.best-net>=self.band:
            return "TRAIL"
        if (all_rules or policy=="reversal") and self.down>=2:
            return "REV"
        return None


def classify(accounts):
    original = {(a,k) for a,b,k,pnl in accounts["reference"].trades}
    results = {}
    for name,a in accounts.items():
        row = a.result()
        check(len(a.paths)==len(a.trades))
        other = [pnl for i,j,k,pnl in a.trades if (i,k) not in original]
        row.update(other=len(other),other_net=sum(other),paths=a.paths,
                   mfe=sum(x["mfe"] for x in a.paths),mae=sum(x["mae"] for x in a.paths))
        results[name] = row
    return results


def receipt(latest):
    stamp = latest["as_of"][:19].replace("-","").replace("T","").replace(":","")
    fields = ["T284",stamp,latest["action"],str(latest["samples"])]
    for name in REPORT:
        r = latest["portfolios"][name]
        fields.append(",".join(str(r[k]) for k in ("closed","wins","net","fees","drawdown",
                           "other","other_net","mfe","mae"))+","+str(int(r["halted"])) if r["valid"] else "X")
    body = "~".join(fields)
    return f"{body}~{crc32(body.encode()):08x}"


def display(latest, history):
    print("TITAN 284 | simulated INR | other = different entry sample or leg")
    for name,r in latest["portfolios"].items():
        if not r["valid"]:
            print(name,"UNRESOLVED")
            continue
        print(name,r["closed"],"trades",r["wins"],"wins",f"net={r['net']/100:.2f}",
              f"DD={r['drawdown']/100:.2f}",r["other"],"other",f"otherNet={r['other_net']/100:.2f}")
        if name in ("reference","protect","selective"):
            for x in r["paths"]:
                print(x["leg"],x["entry"],x["exit"],x["reason"],"score",x["score"],
                      f"MFE={x['mfe']/100:.2f} MAE={x['mae']/100:.2f} net={x['net']/100:.2f}")
    print("Risk lab | common eligible days",history["risk_days"],"| no promotion")
    if history["risk_days"]>1:
        for name,t in history["risk_totals"].items():
            print(name,t["trades"],"trades",f"net={t['net']/100:.2f}",
                  "mean",f"{t['net']/100/t['trades']:.2f}" if t["trades"] else "N/A")
    print("Android risk comparison | copy T284 only")
    print(receipt(latest))
