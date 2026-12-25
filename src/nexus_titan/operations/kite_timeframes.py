"""Synthetic-only trailing closed-minute alignment and directional error attribution."""
from dataclasses import dataclass
from datetime import datetime, timedelta, time
from collections import Counter

from nexus_titan.data.kite_readonly import _aware
from nexus_titan.operations.kite_portfolio import require, digest
from nexus_titan.operations.kite_baskets import _json


@dataclass(frozen=True)
class MinuteClose:
    symbol: str
    end: datetime
    received: datetime
    paise: int


def align(symbol, as_of, closes):
    """Use consecutive completed 1m, 5m and 15m close-to-close changes.

    End timestamps are exclusive. Missing or late current bars cannot be
    replaced with older ones. Do not include future bars in the evidence pin.
    """
    now = _aware(as_of)
    anchor = now.replace(hour=9,minute=15,second=0,microsecond=0)
    require(symbol in ("NIFTY","BANKNIFTY") and anchor <= now and now.time()<time(15,30)
            and len(closes)<=375, "Invalid session")
    prices = {}
    for row in closes:
        require(type(row) is MinuteClose, "Invalid minute")
        end, received = _aware(row.end), _aware(row.received)
        if received > now:
            continue
        require(anchor < end <= received and end.second == end.microsecond == 0
                and row.symbol==symbol and type(row.paise) is int and 0<row.paise<=10**8
                and end not in prices, "Invalid or duplicate minute")
        prices[end] = row.paise
    count = (now-anchor)//timedelta(minutes=1)
    ends = [anchor+timedelta(minutes=count//m*m) for m in (1,5,15)]
    first = ends[-1]-timedelta(minutes=15)
    require(first>anchor, "Insufficient history")
    span = [first+timedelta(minutes=i) for i in range((ends[0]-first)//timedelta(minutes=1)+1)]
    require(all(t in prices for t in span), "Missing closed minute")
    signals = {}
    for m,end in zip((1,5,15),ends):
        delta = prices[end] - prices[end-timedelta(minutes=m)]
        signals[str(m)] = "UP" if delta>0 else "DOWN" if delta<0 else "FLAT"
    direction = signals["1"] if len(set(signals.values()))==1 else "MIXED"
    return dict(direction=direction, signals=signals, ends=[t.isoformat() for t in ends],
                evidence=digest(_json([symbol,[(t.isoformat(),prices[t]) for t in span]])))


def errors(history):
    """Compare a vote to the subsequent spot move, independently of fills."""
    counts = Counter()
    for current,nxt in zip(history,history[1:]):
        if "decision" not in current:
            continue
        decision = current["decision"]
        move = nxt["spot"]-current["spot"]
        actual = "BUY" if move>0 else "SELL" if move<0 else "FLAT"
        for role,vote in decision["votes"].items():
            result = ("abstained" if vote=="HOLD" else "correct" if vote==actual
                      else "flat" if not move else "wrong_way")
            counts[f"{role}/{current.get('regime','ALL')}/{result}"] += 1
        if len(set(decision["votes"].values()))>1:
            counts["disagreement"] += 1
        if decision["status"]=="TIMEFRAME_HOLD":
            counts["timeframe_hold"] += 1
    return dict(counts)
