"""Bounded, brokerless synthetic walk-forward diagnostics. No external feed.

One synthetic timeline per run. Closed results are research records only.
No scoring feedback into risk limits, agent weights or active strategies.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
from random import Random
import struct
import tempfile

from nexus_titan.data.kite_readonly import IST
from nexus_titan.intelligence.calibration import CalibrationObservation, ProbabilityCalibrator
from nexus_titan.operations.kite_baskets import _json
from nexus_titan.operations.kite_chain_review import Sample, review_chain
from nexus_titan.operations.kite_portfolio import digest, require
from nexus_titan.operations.stage130_greeks_iv import estimate_option
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore

TOPIC = "synthetic-regime-v1"
LIMIT = 96
SPLIT = 48
START = datetime(2026, 12, 18, 10, tzinfo=IST)
EXPIRY = datetime(2026, 12, 31, 15, 30, tzinfo=IST)
PAIRS = [(s,k) for s in ("CE","PE") for k in (90,95,100,105,110)]


def fixture(i, *, retest=False):
    """Deterministic, distinct timestamp windows with deliberately adverse paths."""
    require(type(i) is int and 0 <= i < LIMIT, "Outside fixture range")
    require(type(retest) is bool, "Invalid fixture cohort")
    rng = Random(i + (28301 if retest else 8301))
    symbol = ("NIFTY","BANKNIFTY")[i % 2]
    master = ("instrument_token,tradingsymbol,name,expiry,strike,tick_size,lot_size,"
              "instrument_type,segment,exchange\n" + "".join(
                  f"{t},{s}{k},{symbol},2026-12-31,{k},0.05,10,{s},NFO-OPT,NFO\n"
                  for t,(s,k) in enumerate(PAIRS,1))).encode()
    mode = ("rise","fall","range","shock","reversal","thin","disagree","retry")[(i//2)%8]
    sign = -1 if mode=="fall" else 1 if mode=="rise" else rng.choice([-1,1])
    path = [0,1,2,3,4,5,6,5,4,3]
    if mode=="range":
        path = [0,1,0,1,0,1,0,1,0,1]
    if mode=="shock":
        path[4:] = [-5,-4,-3,-2,-1,0]
    if mode=="reversal":
        path[4:] = [1,0,-1,-2,-3,-4]
    scale = rng.randint(34,55)
    samples = []
    for j, step in enumerate(path):
        now = START+timedelta(seconds=i*12+j)
        ts = int(now.timestamp())
        spot = 10000+step*sign*scale
        reference = 10000-step*sign*10 if mode=="disagree" and j==3 else spot
        depth = 1 if (mode=="thin" and j in (4,5)) or (mode=="retry" and j==6) else 100
        data = bytearray(struct.pack(">H",len(PAIRS)))
        for token,(side,strike) in enumerate(PAIRS,1):
            price = estimate_option(spot=reference/100, strike=strike, rate=0., side=side,
                                    years=(EXPIRY-now).total_seconds()/31536000, volatility=.85).price
            mid = 5*round(price*20)
            packet = bytearray(184)
            for off,value in ((0,token),(4,mid),(16,200+j),(44,ts),(48,200+token+j),
                              (60,ts),(64,depth),(68,mid-5),(124,depth),(128,mid+5)):
                struct.pack_into(">I",packet,off,value)
            data.extend(struct.pack(">H",184)+packet)
        samples.append(Sample(now,spot,bytes(data)))
    return master, samples, mode


def trial(i):
    master, samples, mode = fixture(i)
    args = dict(capital=100000, close_from=6, slippage_bps=25)
    results = {}
    for name, gate in (("baseline",False),("filtered",True)):
        receipt = review_chain(master,samples,regime_filter=gate,**args)
        body = receipt["body"]
        book = body["portfolio"]
        require(not book["positions"] and not book["broker_orders_transmitted"]
                and not book["paper_order_authorized"] and not book["live_trading_authorized"]
                and Decimal(book["cash"])-args["capital"] ==
                sum(Decimal(t["net"]) for t in book["closed"]), "Unreconciled replay")
        results[name] = dict(net=book["realized"], fees=book["fees"], closed=len(book["closed"]),
                             sha256=receipt["sha256"])
    history = body["history"]
    labels = []
    for tick, nxt in zip(history,history[1:]):
        if "decision" not in tick or tick["regime"]=="WARMUP":
            continue
        decision = tick["decision"]
        direction = "BUY" if nxt["spot"]>tick["spot"] else "SELL" if nxt["spot"]<tick["spot"] else "FLAT"
        labels.append(dict(at=tick["timestamp"], resolved=nxt["timestamp"],
                           regime=tick["regime"], votes=decision["votes"], outcome=direction,
                           status=decision["status"], shape=decision.get("shape")))
    return dict(index=i, symbol=body["symbol"], mode=mode, results=results, labels=labels,
                events=[t["result"] for t in history if "result" in t],
                ended=history[-1]["timestamp"])


def score(rows):
    """Freeze smoothed direction hit rates before the synthetic holdout."""
    data = {}
    for role in ("spot","paired_premiums"):
        counts = Counter()
        hits = Counter()
        observations = []
        correct = abstained = 0
        for row in rows:
            for label in row["labels"]:
                vote = label["votes"][role]
                if vote == "HOLD":
                    abstained += 1
                    continue
                key = (label["regime"],vote)
                hit = vote == label["outcome"]
                if row["index"] < SPLIT:
                    counts[key] += 1
                    hits[key] += int(hit)
                else:
                    probability = (hits[key]+1)/(counts[key]+2)
                    observations.append(CalibrationObservation(
                        role+label["at"], probability, hit, datetime.fromisoformat(label["at"]),
                        datetime.fromisoformat(label["resolved"])))
                    correct += int(hit)
        report = ProbabilityCalibrator().evaluate(observations)
        data[role] = dict(training=sum(counts.values()), holdout=len(observations),
                          correct=correct, abstained=abstained, brier=report.brier_score,
                          ece=report.expected_calibration_error, bins=[asdict(b) for b in report.bins],
                          rates={f"{r}/{v}":(hits[r,v]+1)/(n+2) for (r,v),n in counts.items()})
    return data


def record(row, previous):
    raw = _json(row)
    return LearningRecord(f"{TOPIC}:{row['index']:03d}",TOPIC,raw,"SYNTHETIC",
                          row["ended"],0.,digest(previous+raw),("synthetic","review-only"))


def read(store):
    rows, tip = [], digest(TOPIC)
    records = store.list_learnings(limit=LIMIT+1)
    require(len(records)<=LIMIT, "Unexpected ledger size")
    for item in reversed(records):
        row = json.loads(item.content)
        require(row["index"]==len(rows) and record(row,tip)==item, "Ledger mismatch")
        tip = item.evidence
        rows.append(row)
    return rows,tip


def summary(rows, tip):
    validation = rows[SPLIT:]
    comparison = {}
    for name in ("baseline","filtered"):
        values = [row["results"][name] for row in validation]
        comparison[name] = dict(closed=sum(x["closed"] for x in values),
                                net=str(sum(Decimal(x["net"]) for x in values)))
    modes = {}
    for row in validation:
        m = modes.setdefault(row["mode"], dict(sessions=0,baseline=0,filtered=0))
        m["sessions"] += 1
        for name in ("baseline","filtered"):
            m[name] += row["results"][name]["closed"]
    return dict(schema=TOPIC, holdout_by_path=modes, completed=len(rows), target=LIMIT, tip=tip,
                holdout_sessions=len(validation), holdout_comparison=comparison,
                agents=score(rows), events=dict(Counter(x for r in rows for x in r["events"])),
                synthetic=True, independent_market_evidence=0, broker_orders_transmitted=0,
                live_trading_authorized=False, paper_order_authorized=False,
                strategy_promotion_authorized=False, weight_change_authorized=False)


def write(path, value):
    with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as out:
        out.write(_json(value))
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name,path)


def initialize(root):
    root.mkdir(mode=0o700,parents=True,exist_ok=False)
    LearningStore(root/"lab.sqlite")
    write(root/"control.json","PAUSED")
    write(root/"latest.json",summary([],digest(TOPIC)))


def restore(snapshot, root, expected_tip):
    """Restore into a new, paused lab only. Pin supplied separately by operator."""
    require(snapshot.stat().st_size < 4000000, "Oversized backup")
    rows = json.loads(snapshot.read_text())
    require(type(rows) is list and 0<len(rows)<=LIMIT, "Invalid backup")
    records,tip = [],digest(TOPIC)
    for i,row in enumerate(rows):
        require(row["index"]==i, "Sequence mismatch")
        item = record(row,tip)
        tip = item.evidence
        records.append(item)
    require(tip==expected_tip, "Wrong restore checkpoint")
    initialize(root)
    store = LearningStore(root/"lab.sqlite")
    store.add_learnings_once(records)
    require(read(store)==(rows,tip), "Restore mismatch")
    write(root/"latest.json",summary(rows,tip))


@contextmanager
def _lock(path):
    import fcntl
    with path.open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        yield


def command(root, action, batch=4):
    """Single Linux writer. Pause takes effect before the next batch commits."""
    require(type(batch) is int and 1<=batch<=12, "Invalid batch")
    control = root/"control.json"
    latest = root/"latest.json"
    db = root/"lab.sqlite"
    switch = root/"switch.lock"
    if action=="pause":
        with _lock(switch):
            write(control,"PAUSED")
    with _lock(root/"lab.lock"):
        require(db.is_file() and latest.is_file(), "Missing state")
        store = LearningStore(db,read_only=True)
        rows,tip = read(store)
        old = json.loads(latest.read_text())
        size = old["completed"]
        require(type(size) is int and 0<=size<=len(rows)
                and old["tip"]==(record_tip(rows[:size])), "Rollback or changed history")
        if action=="resume":
            with _lock(switch):
                write(control,"RUNNING")
        elif action=="step":
            if control.read_text() == _json("RUNNING") and len(rows)<LIMIT:
                items = []
                for i in range(len(rows),min(LIMIT,len(rows)+batch)):
                    if control.read_text() != _json("RUNNING"):
                        break
                    item = record(trial(i),tip)
                    items.append(item)
                    tip = item.evidence
                with _lock(switch):
                    if control.read_text() == _json("RUNNING"):
                        LearningStore(db).add_learnings_once(items)
                rows,tip = read(store)
        else:
            require(action in ("status","pause"), "Unknown command")
        if action=="pause":
            with _lock(switch):
                write(control,"PAUSED")
        result = summary(rows,tip)
        if rows and (size!=len(rows) or not (root/"backup.json").exists()):
            write(root/"backup.json",rows)
        write(latest,result)
        return dict(result, running=control.read_text()==_json("RUNNING"))


def record_tip(rows):
    tip = digest(TOPIC)
    for row in rows:
        tip = record(row,tip).evidence
    return tip


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("action",choices=["init","resume","pause","step","status","restore"])
    parser.add_argument("--snapshot",type=Path)
    parser.add_argument("--tip")
    args = parser.parse_args()
    if args.action=="init":
        initialize(args.root)
    elif args.action=="restore":
        restore(args.snapshot,args.root,args.tip)
    else:
        print(_json(command(args.root,args.action)))
