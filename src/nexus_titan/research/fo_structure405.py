"""Causal chart-structure observations, not trading signals or execution."""
from dataclasses import dataclass
from datetime import datetime
from nexus_titan.research.fo_candlesticks395 import Candle, validate

VERSION="405.1"
# Fixed, unfitted research conventions.
WING=2
TOL=0.0015
BREAK_BUFFER=0.0005
RETEST_BARS=3
MAX_PROJECTION=20
PATTERNS=("double_top","double_bottom","head_shoulders","inverse_head_shoulders",
          "ascending_triangle","descending_triangle","symmetrical_triangle","rectangle")

@dataclass(frozen=True,slots=True)
class Pivot:
    side: str
    index: int
    price: float
    formed_at: datetime
    available_at: datetime

@dataclass(frozen=True,slots=True)
class Event:
    kind: str
    direction: str
    index: int
    available_at: datetime
    level: float
    anchor_indices: tuple[int,...]
    prior_bias: str
    research_only: bool=True
    trade_authorized: bool=False

@dataclass(frozen=True,slots=True)
class Snapshot:
    index: int
    available_at: datetime
    bias: str
    support: float | None
    resistance: float | None
    support_touches: int
    resistance_touches: int
    support_line: float | None
    resistance_line: float | None

def near(a,b):return abs(a-b)<=TOL*max(a,b)
def above(value,level):return value>level*(1+BREAK_BUFFER)
def below(value,level):return value<level*(1-BREAK_BUFFER)

def pivot_at(bars,i):
    """At closed index i, only the center i-WING is newly confirmable."""
    j=i-WING
    if j<WING:return None
    c=bars[j];others=bars[j-WING:j]+bars[j+1:i+1]
    high=all(c.high>b.high for b in others)
    low=all(c.low<b.low for b in others)
    if high==low:return None # ambiguous outside bar or neither; no intrabar sequence inference
    return Pivot("high" if high else "low",j,c.high if high else c.low,
                 c.close_time,bars[i].close_time)

def line_at(a,b,i):
    if not a.index<b.index<=i or i-b.index>MAX_PROJECTION:return None
    value=b.price+(b.price-a.price)*(i-b.index)/(b.index-a.index)
    return value if value>0 else None

def alternating(pivots):
    """Consecutive same-side pivots collapse to the more extreme; no future rewrites of prior outputs."""
    out=[]
    for q in pivots:
        if out and q.side==out[-1].side:
            if (q.side=="high" and q.price>out[-1].price) or (q.side=="low" and q.price<out[-1].price):
                out[-1]=q
        else:out.append(q)
    return out

def structural_bias(highs,lows):
    if len(highs)<2 or len(lows)<2:return "unknown"
    if above(highs[-1].price,highs[-2].price) and above(lows[-1].price,lows[-2].price):return "up"
    if below(highs[-1].price,highs[-2].price) and below(lows[-1].price,lows[-2].price):return "down"
    return "range"

def formations(pivots,i):
    """Return distinct geometry hypotheses with fixed anchors and a projected neckline/boundary."""
    q=alternating(pivots)
    candidates=[]
    if len(q)>=3:
        a,b,c=q[-3:]
        if near(a.price,c.price):
            if a.side=="high" and below(b.price,min(a.price,c.price)):
                candidates.append(("double_top","down",b.price,(a,b,c)))
            elif a.side=="low" and above(b.price,max(a.price,c.price)):
                candidates.append(("double_bottom","up",b.price,(a,b,c)))
    if len(q)>=5:
        a,b,c,d,e=q[-5:]
        neck=line_at(b,d,i)
        if neck is not None and near(a.price,e.price):
            if a.side=="high" and above(c.price,max(a.price,e.price)) and max(b.price,d.price)<min(a.price,e.price):
                candidates.append(("head_shoulders","down",neck,(a,b,c,d,e)))
            if a.side=="low" and below(c.price,min(a.price,e.price)) and min(b.price,d.price)>max(a.price,e.price):
                candidates.append(("inverse_head_shoulders","up",neck,(a,b,c,d,e)))
    if len(q)>=4:
        anchors=tuple(q[-4:]);h1,h2=[x for x in anchors if x.side=="high"];l1,l2=[x for x in anchors if x.side=="low"]
        top=line_at(h1,h2,i);bottom=line_at(l1,l2,i)
        if top is not None and bottom is not None and bottom<top:
            flat_h=near(h1.price,h2.price);flat_l=near(l1.price,l2.price)
            rising_l=above(l2.price,l1.price) and not flat_l
            falling_h=below(h2.price,h1.price) and not flat_h
            if flat_h and rising_l:name="ascending_triangle"
            elif falling_h and flat_l:name="descending_triangle"
            elif falling_h and rising_l:name="symmetrical_triangle"
            elif flat_h and flat_l:name="rectangle"
            else:name=None
            if name:
                candidates.extend((name,d,level,anchors) for d,level in (("up",top),("down",bottom)))
    return tuple(candidates)

def scan(bars,*,as_of,minutes):
    """Replay one closed bar at a time. No cross-gap data or future pivot use."""
    bars=tuple(bars);validate(bars,as_of,minutes)
    pivots=[];alt_pivots=[];highs=[];lows=[];events=[];snapshots=[]
    consumed=set();confirmed=set();wick_seen=set();active=[];bias="unknown"
    def emit(kind,direction,i,level,anchors,prior):
        events.append(Event(kind,direction,i,bars[i].close_time,level,anchors,prior))
    for i,c in enumerate(bars):
        # Pivots known strictly before this bar; do not break newly confirmed pivots on same bar.
        structural=structural_bias(highs,lows)
        if bias=="unknown" and structural in ("up","down"):bias=structural
        before=bias
        if i:
            prev=bars[i-1]
            # Resolve old close-breaks only on subsequent bars, at the frozen break level.
            remaining=[]
            for direction,level,anchors,start,retested in active:
                if i-start>RETEST_BARS:continue
                invalid=(below(c.close,level) if direction=="up" else above(c.close,level))
                if invalid:
                    emit("failed_break",direction,i,level,anchors,before)
                    continue
                # Touch the tolerance zone without traversing far beyond it, then close outside.
                touched=(near(c.low,level) and above(c.close,level)) if direction=="up" else (near(c.high,level) and below(c.close,level))
                if touched and not retested:
                    emit("retest_hold",direction,i,level,anchors,before);retested=True
                remaining.append((direction,level,anchors,start,retested))
            active=remaining
            candidates=[]
            for direction,items in (("up",highs),("down",lows)):
                if not items:continue
                q=items[-1];level=q.price;key=(direction,q.index)
                if key in consumed:continue
                cross=(not above(prev.close,level) and above(c.close,level)) if direction=="up" else (not below(prev.close,level) and below(c.close,level))
                wick=(above(c.high,level) and c.close<=level) if direction=="up" else (below(c.low,level) and c.close>=level)
                if cross:candidates.append((direction,q))
                elif wick and key not in wick_seen:
                    emit("wick_rejection",direction,i,level,(q.index,),before);wick_seen.add(key)
            # A bar cannot simultaneously assert opposite close crossings; defensively abstain.
            if len(candidates)==1:
                direction,q=candidates[0]
                kind="bos" if before==direction else "choch" if before in ("up","down") else "initial_break"
                emit(kind,direction,i,q.price,(q.index,),before)
                active.append((direction,q.price,(q.index,),i,False));consumed.add((direction,q.index));bias=direction
            # Chart formations confirmed by a later closing break of prior-available geometry.
            prior_form={(name,d,tuple(x.index for x in a)):level for name,d,level,a in formations(alt_pivots[-5:],i-1)}
            for name,d,level,anchors in formations(alt_pivots[-5:],i):
                ids=tuple(x.index for x in anchors)
                key=(name,d,ids)
                if key in confirmed or key not in prior_form:continue
                # All anchors must have been available before the previous close, as well.
                # Prevent newly confirmed pivot geometry from being backdated into crossover.
                if any(x.available_at>prev.close_time for x in anchors):continue
                prev_level=prior_form[key]
                cross=(not above(prev.close,prev_level) and above(c.close,level)) if d=="up" else (not below(prev.close,prev_level) and below(c.close,level))
                if cross:
                    emit(name,d,i,level,ids,before);confirmed.add(key)
        q=pivot_at(bars,i)
        if q:
            pivots.append(q);(highs if q.side=="high" else lows).append(q)
            alt_pivots=alt_pivots[:-1]+alternating([alt_pivots[-1],q]) if alt_pivots else [q]
        support=lows[-1].price if lows else None
        resistance=highs[-1].price if highs else None
        snapshots.append(Snapshot(i,c.close_time,bias,support,resistance,
            sum(near(x.price,support) for x in lows[-10:]) if support is not None else 0,
            sum(near(x.price,resistance) for x in highs[-10:]) if resistance is not None else 0,
            line_at(*lows[-2:],i) if len(lows)>=2 else None,
            line_at(*highs[-2:],i) if len(highs)>=2 else None))
    return dict(pivots=tuple(pivots),events=tuple(events),snapshots=tuple(snapshots),
                research_only=True,trade_authorized=False)
