"""Offline, flat-session research only. Rebuild evidence from durable daily journals."""
from contextlib import closing
from datetime import datetime
import fcntl
import json
from pathlib import Path
import re
import sqlite3
from zlib import crc32

from nexus_titan.operations import dhan_portfolio as portfolio
from nexus_titan.operations.dhan_study import Study, paired
from nexus_titan.operations.dhan_attribution import Attribution, mobile
from nexus_titan.operations import dhan_session_watch as watch
from nexus_titan.operations.dhan_strategy import ROLES, INITIAL, book
from nexus_titan.data.dhan_readonly import check


def counter():
    return dict(higher=0, calls=0, missed=0)


def evaluate(directory):
    final = watch.read(directory, True)
    stamp = datetime.fromisoformat(final["as_of"])
    check(stamp.astimezone(watch.m.feed.IST).date().isoformat() == directory.name)
    check(final["net"] == final["cash"] - INITIAL)
    roles = ("baseline", *ROLES, "candidate")
    legs = {key: {name: counter() for name in roles} for key in book.LEGS}
    last = None
    details = dict(quote=0, risk=0, reconnect=0, gaps={})
    faults = {}
    pauses = vetoes = wins = drawdown = 0
    accounts = portfolio.Replay()
    study = Study()
    audit = Attribution()
    peak = INITIAL
    with closing(sqlite3.connect((directory/"events.sqlite").as_uri()+"?mode=ro", uri=True)) as db:
        for kind, raw, saved in db.execute("SELECT kind,snapshot,report FROM events ORDER BY seq"):
            r = json.loads(saved)
            snap = json.loads(raw)
            audit.event(snap, r)
            accounts.event(snap, r)
            study.event(snap, r)
            pauses += kind == "PAUSE"
            details["quote"] += r["action"] == "VETO_QUOTE"
            details["risk"] += r["action"] == "VETO_RISK"
            details["reconnect"] += r["action"] == "PAUSED_RECONNECT"
            if kind == "PAUSE" and "gap" in r and r["action"] != "PAUSED_RECONNECT":
                key = r["gap"]
                details["gaps"][key] = details["gaps"].get(key, 0) + 1
                if "delta" in r:
                    d = r["delta"]
                    bucket = faults.setdefault(d["source"]+"_"+key, dict(events=0, min_seconds=0, min_volume=0))
                    bucket["events"] += 1
                    for axis in ("seconds", "volume"):
                        bucket["min_"+axis] = min(bucket["min_"+axis], d[axis])
            vetoes += r["action"] in ("VETO_RISK", "VETO_QUOTE")
            wins += (r["fill"] or {}).get("pnl", 0) > 0
            if r["equity"] is not None:
                peak = max(peak, r["equity"])
                drawdown = max(drawdown, peak-r["equity"])
            if last:
                prev, votes = last
                fresh = snap and (datetime.fromisoformat(snap["received"]) -
                                  datetime.fromisoformat(prev["received"])).total_seconds() <= 5
                for leg, flags in votes.items():
                    for role in roles:
                        if role != "baseline" and not flags[role]:
                            continue
                        counts = legs[leg][role]
                        if fresh:
                            counts["calls"] += 1
                            counts["higher"] += snap["rows"][leg]["bid"] > prev["rows"][leg]["bid"]
                        else:
                            counts["missed"] += 1
            last = (snap, r["votes"]) if snap else None
    scores = {name: {key: sum(row[name][key] for row in legs.values()) for key in counter()}
              for name in roles}
    for role in ROLES:
        check(all(scores[role][k] == v for k, v in final["scores"][role].items()))
    complete = final["action"] == "STOPPED" and final["stage"] == "SESSION_END"
    return dict(portfolios=accounts.finish(final, drawdown), study=study.finish(final), attribution=audit.finish(final, vetoes), as_of=final["as_of"], action=final["action"], samples=final["samples"],
                closed=final["closed"], net=final["net"], fees=final["fees"], wins=wins,
                faults=faults, details=details, pauses=pauses, vetoes=vetoes, drawdown=drawdown, scores=scores, legs=legs,
                eligible=complete and scores["baseline"]["calls"] > 0,
                promotion=False, simulation_only=True, broker_orders=0)


def receipt(row):
    stamp = datetime.fromisoformat(row["as_of"]).astimezone(watch.m.feed.IST)
    items = ["T277", stamp.strftime("%Y%m%d%H%M%S"), row["action"]]
    items.extend(row[k] for k in ("samples", "closed", "net", "fees", "wins", "pauses", "vetoes", "drawdown"))
    for key in ("baseline", *ROLES, "candidate"):
        items.extend(row["scores"][key][k] for k in ("higher", "calls", "missed"))
    body = ".".join(map(str, items))
    return f"{body}.{crc32(body.encode()):08x}"


def review(root):
    with (root/"owner.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        latest = watch.current(root)
        rows = []
        for folder in sorted(root.iterdir()):
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", folder.name):
                continue
            check(not folder.is_symlink() and folder.name <= latest.name)
            if folder != latest and watch.read(folder)["samples"] == 0:
                continue
            rows.append(evaluate(folder))
        check(rows and rows[-1]["as_of"][:10] == latest.name)
    pool = [row for row in rows if row["eligible"]]
    history = {role: {k: sum(row["scores"][role][k] for row in pool) for k in counter()}
               for role in ("baseline", *ROLES, "candidate")}
    fees = sum(row["fees"] for row in pool)
    comparisons = paired([entry for row in pool for entry in row["study"]["entries"]])
    return rows[-1], dict(portfolios=portfolio.summary(pool), paired=comparisons, fees_paise=fees, gross_paise=fees+sum(row["net"] for row in pool),
                          reviewed=len(rows), session_end_with_labels=len(pool),
                          scores=history, closed=sum(row["closed"] for row in pool),
                          net_paise=sum(row["net"] for row in pool), promotion=False)


def main():
    try:
        latest, history = review(Path.cwd()/"sessions")
    except (Exception, KeyboardInterrupt):
        print("REVIEW BLOCKED | Check worker lock, last sample and journal audit. No restart.")
        return 1
    print("Paper only | replay passed | flat | 0 broker orders | no promotion")
    print(latest["as_of"], latest["action"], "samples", latest["samples"],
          "closed", latest["closed"], "net INR", f"{latest['net']/100:.2f}")
    print("Vetoes and pause events", watch.encode(latest["details"]))
    print("Regressions by source and leg", watch.encode(latest["faults"]) if latest["faults"] else "no delta records")
    print("Next bid by leg", watch.encode(latest["legs"]))
    print("EVOLVE research | session-end journals with labels only | next bid higher, not returns")
    print(watch.encode({k:v for k,v in history.items() if k not in ("paired","portfolios")}))
    audit = latest["attribution"]
    print("Session diagnostics (paise)", watch.encode({k:v for k,v in audit.items() if k != "trades"}))
    for i,t in enumerate(audit["trades"],1):
        print(i,t["leg"],t["start"],t["end"],t["reason"],"INR",
              " ".join(f"{k}={t[k]/100:.2f}" for k in ("movement","spread","slip","gross","fees","net")))
    print("Legacy summary")
    print(receipt(latest))
    print('Android trade review | copy only the T281 line')
    print(mobile(receipt(latest), audit))
    study = latest["study"]
    print("RESEARCH ONLY | same entries | no promotion or weight change")
    print("Pause groups after first sample",study["pause_groups"],"resumed",study["resumed"],
          "longest resumed interval ms",study["longest_resumed_interval_ms"])
    for i,entry in enumerate(study["entries"],1):
        print(i,entry["leg"],entry["regime"],"cost INR",f"{entry['cost_paise']/100:.2f}",
              "5s/15s paise",entry["change_paise"])
    for title, trials in (("Latest",study["paired"]),("Eligible history",history["paired"])):
        print(title,"paired INR | missing windows excluded | independent trades")
        for name,t in trials.items():
            print(name,t["pairs"],"pairs",t["kept"],"kept",t["excluded"],"missing",
                  f"base={t['base']/100:.2f} trial={t['trial']/100:.2f}" if t["pairs"] else "N/A")
    portfolio.display(latest, history["portfolios"])
    return 0
