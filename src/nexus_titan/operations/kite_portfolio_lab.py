"""Isolated synthetic research. No broker endpoint or strategy activation.

Each synthetic episode has 16 successive windows. Cash carries within an
episode. Use the same starting cash for each independent experiment. The
first three episodes determine ranks, the last three can only reject them.
"""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import sqlite3

from nexus_titan.operations.kite_baskets import _json
from nexus_titan.operations.kite_chain_review import review_chain
from nexus_titan.operations.kite_portfolio import digest, require
from nexus_titan.operations.kite_regime_lab import fixture, LIMIT, SPLIT, write
from nexus_titan.operations.kite_timeframes import MinuteClose, errors
from nexus_titan.risk.portfolio_risk import PortfolioRiskConfig

SCHEMA = "portfolio-lab-v1"
NAMES = ("regime","aligned","adaptive")
EPISODE = 16
POLICY = PortfolioRiskConfig()


def context(symbol, first):
    # Fixed pre-window synthetic history, never derived from future prices.
    now = first.received.replace(second=0,microsecond=0)
    slope = 1 if symbol=="NIFTY" else -1
    anchor = now.replace(hour=10,minute=0)
    def close(t):
        offset = (t-anchor)//timedelta(minutes=1)
        price = 10000 + slope*(offset if offset<5 else 8-offset)
        return MinuteClose(symbol,t,t,price)
    return tuple(close(now-timedelta(minutes=i)) for i in range(30,-1,-1))


def allocation(start, cash, peak, streak):
    require(type(start) is int and 0<start<=10**8 and type(streak) is int and streak>=0
            and cash.is_finite() and peak.is_finite() and peak>=max(cash,start), "Bad balances")
    remaining = D(start)*D(str(POLICY.daily_loss_limit_pct))/100 + min(D(0),cash-start)
    drawdown = (peak-cash)*100/peak
    if cash<=0 or remaining<=0 or streak>=POLICY.consecutive_loss_limit or drawdown>=D(str(POLICY.max_drawdown_limit_pct)):
        return dict(budget=0,lots=0,reason="CIRCUIT_BREAKER")
    risk = min(cash,D(start))*D(str(POLICY.max_risk_per_trade_pct))/100
    budget = int(min(risk/(1+streak),remaining))
    # Synthetic five-point spreads, ten units per lot. Keep a cost cushion.
    lots = min(5,budget//55)
    return dict(budget=budget,lots=lots,reason="ELIGIBLE" if lots else "BELOW_ONE_LOT")


def window(i, start, previous):
    master,samples,mode = fixture(i)
    symbol = ("NIFTY","BANKNIFTY")[i%2]
    frames = context(symbol,samples[0])
    output = {}
    for name in NAMES:
        prior = previous[name] if i%EPISODE else None
        cash = D(prior["cash"]) if prior else D(start)
        peak = D(prior["peak"]) if prior else D(start)
        streak = prior["streak"] if prior else 0
        day = allocation(start,cash,peak,streak)
        lots = day["lots"] if name=="adaptive" else min(day["lots"],1)
        events, mistakes, pin = [], {}, None
        net = fees = D(0)
        closed = 0
        if lots:
            receipt = review_chain(master,samples,capital=int(cash),lots=lots,
                                   regime_filter=True,minute_closes=None if name=="regime" else frames,
                                   loss_budget=day["budget"],slippage_bps=25,close_from=6)
            body = receipt["body"]
            book = body["portfolio"]
            require(not book["positions"] and not book["broker_orders_transmitted"]
                    and not body["paper_order_authorized"] and not body["live_trading_authorized"],
                    "Open exposure or unauthorized output")
            closed = len(book["closed"])
            net = sum((D(t["net"]) for t in book["closed"]),D(0))
            fees = sum((D(t["fees"]) for t in book["closed"]),D(0))
            require(D(book["cash"])==int(cash)+net and fees==D(book["fees"]), "Reconciliation failed")
            for trade in book["closed"]:
                streak = streak+1 if D(trade["net"])<0 else 0
            events = [e["result"] for e in body["history"] if "result" in e]
            mistakes = errors(body["history"])
            pin = receipt["sha256"]
        output[name] = dict(cash=str(cash+net),peak=str(max(peak,cash+net)),streak=streak,
                            lots=lots,budget=day["budget"],reason=day["reason"],closed=closed,
                            net=str(net),fees=str(fees),events=events,diagnostics=mistakes,receipt=pin)
    return dict(index=i,symbol=symbol,path=mode,policies=output)


def metrics(rows,name):
    values = [row["policies"][name] for row in rows]
    net = sum((D(v["net"]) for v in values),D(0))
    closed = sum(v["closed"] for v in values)
    counts = Counter()
    for v in values:
        counts.update(v["diagnostics"])
    return dict(net=str(net),closed=closed,fees=str(sum((D(v["fees"]) for v in values),D(0))),
                per_close=str(net/closed) if closed else None,
                peak_loss=str(max((D(v["peak"])-D(v["cash"]) for v in values),default=D(0))),
                blocked=sum(not v["lots"] for v in values),diagnostics=dict(counts),
                fills=dict(Counter(x for v in values for x in v["events"])))


def rank(rows):
    scores = []
    for name in NAMES:
        fit, test = metrics(rows[:SPLIT],name), metrics(rows[SPLIT:],name)
        reasons = []
        for label,m in (("FIT",fit),("HOLDOUT",test)):
            if m["closed"]<6:
                reasons.append(label+"_SPARSE")
            if D(m["net"])<=0:
                reasons.append(label+"_NONPOSITIVE")
        scores.append(dict(name=name,fit=fit,holdout=test,blockers=reasons,
                           status="PENDING" if len(rows)<LIMIT else "REJECTED" if reasons else "REVIEW_ONLY"))
    # Test results never determine the ordering.
    return sorted(scores,key=lambda s:(-D(s["fit"]["net"]),D(s["fit"]["peak_loss"]),s["name"]))


@contextmanager
def transaction(root):
    path = root/"paper.sqlite"
    with closing(sqlite3.connect(path.resolve(strict=True).as_uri()+"?mode=rw",uri=True,timeout=20)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db


def initialize(root,capital=20000):
    require(type(capital) is int and 0<capital<=10**8,"Invalid capital")
    root.mkdir(mode=0o700,parents=True,exist_ok=False)
    with closing(sqlite3.connect(root/"paper.sqlite")) as db, db:
        db.execute("CREATE TABLE journal(seq INTEGER PRIMARY KEY,raw TEXT NOT NULL)")
        db.execute("CREATE TABLE control(id INTEGER PRIMARY KEY,tip TEXT NOT NULL)")
        db.execute("INSERT INTO control VALUES (1,?)",(digest(SCHEMA),))
        append(db,digest(SCHEMA),dict(action="INIT",capital=capital))


def append(db,tip,event):
    raw = _json(event)
    db.execute("INSERT INTO journal(raw) VALUES (?)",(raw,))
    db.execute("UPDATE control SET tip=? WHERE id=1",(digest(tip+raw),))


def read(db):
    rows,tip,state,capital = [],digest(SCHEMA),None,None
    for expected,(seq,raw) in enumerate(db.execute("SELECT seq,raw FROM journal ORDER BY seq"),1):
        require(expected==seq,"Journal gap")
        tip = digest(tip+raw)
        item = json.loads(raw)
        action = item["action"]
        if action=="INIT":
            require(seq==1,"Repeated setup")
            state,capital = "PAUSED",item["capital"]
        elif action=="STEP":
            row = item["row"]
            require(state=="RUNNING" and row["index"]==len(rows)<LIMIT,"Invalid step")
            rows.append(row)
            if len(rows)==LIMIT:
                state = "COMPLETE"
        else:
            require(action in ("PAUSED","RUNNING","HALTED") and state in ("PAUSED","RUNNING"),
                    "Invalid control")
            state = action
    require(capital and db.execute("SELECT tip FROM control WHERE id=1").fetchone()==(tip,),
            "Ledger mismatch")
    return rows,tip,state,capital


def command(root, action, *, expected_tip=None):
    """One transaction per complete replay window. Never persist half a window.

    A stop committed during computation prevents the staged result from
    being recorded. HALTED is terminal for this isolated campaign.
    """
    require(action in ("status","pause","resume","halt","step"),"Invalid command")
    with transaction(root) as db:
        rows,tip,state,capital = read(db)
        if action in ("pause","resume","halt"):
            require(state in ("RUNNING","PAUSED"),"Terminal campaign")
            if action=="resume":
                require(expected_tip==tip,"Resume requires current checkpoint")
            target = dict(pause="PAUSED",resume="RUNNING",halt="HALTED")[action]
            if target!=state:
                append(db,tip,dict(action=target))
    if action=="step" and state=="RUNNING":
        row = window(len(rows),capital,rows[-1]["policies"] if rows else None)
        with transaction(root) as db:
            _,current,mode,_ = read(db)
            if current==tip and mode=="RUNNING":
                append(db,tip,dict(action="STEP",row=row))
    with transaction(root) as db:
        rows,tip,state,capital = read(db)
        result = dict(schema=SCHEMA,completed=len(rows),state=state,capital=capital,tip=tip,
                      synthetic=True,ranking=rank(rows),broker_orders_transmitted=0,
                      paper_order_authorized=False,live_trading_authorized=False,
                      strategy_activation_authorized=False,independent_market_evidence=0)
        write(root/"report.json",result)
        return result


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("action",choices=["init","status","pause","resume","halt","step"])
    parser.add_argument("--tip")
    args = parser.parse_args()
    if args.action=="init":
        initialize(args.root)
    else:
        print(_json(command(args.root,args.action,expected_tip=args.tip)))
