"""Closed-bar pattern hypotheses for Indian F&O research, not execution signals."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite

# Fixed research conventions; no fitted thresholds or guaranteed predictive value.
PATTERNS = {
 "hammer": (1,"bullish",3), "inverted_hammer": (1,"bullish",3),
 "bullish_marubozu": (1,"bullish",3), "dragonfly_doji": (1,"bullish",3),
 "hanging_man": (1,"bearish",3), "shooting_star": (1,"bearish",3),
 "bearish_marubozu": (1,"bearish",4), "gravestone_doji": (1,"bearish",4),
 "spinning_top": (1,"neutral",4), "doji": (1,"neutral",4),
 "bullish_engulfing": (2,"bullish",4), "bearish_engulfing": (2,"bearish",4),
 "bullish_harami": (2,"bullish",5), "bearish_harami": (2,"bearish",5),
 "piercing_line": (2,"bullish",5), "dark_cloud_cover": (2,"bearish",5),
 "tweezer_bottom": (2,"bullish",5), "tweezer_top": (2,"bearish",5),
 "morning_star": (3,"bullish",6), "evening_star": (3,"bearish",6),
 "three_white_soldiers": (3,"bullish",6), "three_black_crows": (3,"bearish",6),
 "rising_three_methods": (5,"bullish",6), "falling_three_methods": (5,"bearish",6),
 "three_inside_up": (3,"bullish",7), "three_inside_down": (3,"bearish",7),
}
RULE_VERSION="395.1"

@dataclass(frozen=True, slots=True)
class Candle:
    close_time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    closed: bool = True

    def __post_init__(self):
        if not isinstance(self.close_time,datetime) or self.close_time.utcoffset() is None:
            raise ValueError("aware timestamp required")
        values=(self.open,self.high,self.low,self.close)
        if any(type(v) not in (float,int) or not isfinite(v) or not 0<v<=1e9 for v in values):
            raise ValueError("invalid price")
        if not self.low<=min(self.open,self.close)<=max(self.open,self.close)<=self.high:
            raise ValueError("invalid OHLC")
        if self.volume is not None and (type(self.volume) not in (float,int) or not isfinite(self.volume) or self.volume<0):
            raise ValueError("invalid volume")
        if type(self.closed) is not bool:raise ValueError("invalid closed flag")

    @property
    def span(self):return self.high-self.low
    @property
    def body(self):return abs(self.close-self.open)
    @property
    def upper(self):return self.high-max(self.open,self.close)
    @property
    def lower(self):return min(self.open,self.close)-self.low
    @property
    def up(self):return self.close>self.open
    @property
    def down(self):return self.close<self.open

def big(c):return c.span>0 and c.body>=.6*c.span
def tiny(c):return c.span>0 and c.body<=.1*c.span
def mid(c):return (c.open+c.close)/2
def inside_body(a,b):return min(a.open,a.close)<min(b.open,b.close) and max(b.open,b.close)<max(a.open,a.close)
def engulf(a,b):return min(b.open,b.close)<=min(a.open,a.close) and max(b.open,b.close)>=max(a.open,a.close) and b.body>a.body
def close_to(a,b,span):return abs(a-b)<=.1*span

def trend(bars):
    closes=[c.close for c in bars[-3:]]
    if len(closes)<3:return "unknown"
    if closes[0]<closes[1]<closes[2]:return "up"
    if closes[0]>closes[1]>closes[2]:return "down"
    return "mixed"

def validate(bars,as_of,minutes):
    if (not isinstance(as_of,datetime) or as_of.utcoffset() is None or
            type(minutes) is not int or not 1<=minutes<=1440 or not 1<=len(bars)<=10000):
        raise ValueError("invalid time or count")
    if any(not isinstance(c,Candle) or not c.closed or c.close_time>as_of for c in bars):
        raise ValueError("open/future or invalid candle")
    if any(b.close_time-a.close_time!=timedelta(minutes=minutes) for a,b in zip(bars,bars[1:])):
        raise ValueError("noncontiguous candles; segment sessions/gaps first")

def shape(name, bars):
    """Evaluate geometry only except the hammer/star trend disambiguation."""
    n,direction,_=PATTERNS[name]
    if len(bars)<n:return False
    q=bars[-n:];c=q[-1];t=trend(bars[:-n])
    if any(x.span<=0 for x in q):return False
    if n==1:
        lower=c.body>0 and c.body<=.4*c.span and c.lower>=2*c.body and c.upper<=.15*c.span
        upper=c.body>0 and c.body<=.4*c.span and c.upper>=2*c.body and c.lower<=.15*c.span
        return {
            "hammer":lower and not tiny(c) and t=="down",
            "inverted_hammer":upper and not tiny(c) and t=="down",
            "hanging_man":lower and not tiny(c) and t=="up",
            "shooting_star":upper and not tiny(c) and t=="up",
            "bullish_marubozu":c.up and c.body>=.9*c.span,
            "bearish_marubozu":c.down and c.body>=.9*c.span,
            "dragonfly_doji":tiny(c) and c.lower>=.7*c.span and c.upper<=.1*c.span,
            "gravestone_doji":tiny(c) and c.upper>=.7*c.span and c.lower<=.1*c.span,
            "spinning_top":not tiny(c) and c.body<=.3*c.span and min(c.upper,c.lower)>=.25*c.span and abs(c.upper-c.lower)<=.2*c.span,
            "doji":tiny(c),
        }[name]
    if n==2:
        a,b=q
        return {
            "bullish_engulfing":a.down and b.up and engulf(a,b),
            "bearish_engulfing":a.up and b.down and engulf(a,b),
            "bullish_harami":a.down and b.up and big(a) and inside_body(a,b) and b.body<=.6*a.body,
            "bearish_harami":a.up and b.down and big(a) and inside_body(a,b) and b.body<=.6*a.body,
            "piercing_line":a.down and b.up and big(a) and b.open<a.low and mid(a)<b.close<a.open,
            "dark_cloud_cover":a.up and b.down and big(a) and b.open>a.high and a.open<b.close<mid(a),
            "tweezer_bottom":a.down and b.up and close_to(a.low,b.low,max(a.span,b.span)),
            "tweezer_top":a.up and b.down and close_to(a.high,b.high,max(a.span,b.span)),
        }[name]
    if n==3:
        a,b,c=q
        inside=lambda x,y: min(x.open,x.close)<=y.open<=max(x.open,x.close)
        return {
            "morning_star":a.down and big(a) and b.body<=.3*a.body and mid(b)<a.close and c.up and big(c) and c.close>mid(a),
            "evening_star":a.up and big(a) and b.body<=.3*a.body and mid(b)>a.close and c.down and big(c) and c.close<mid(a),
            "three_white_soldiers":all(x.up and big(x) for x in q) and a.close<b.close<c.close and inside(a,b) and inside(b,c),
            "three_black_crows":all(x.down and big(x) for x in q) and a.close>b.close>c.close and inside(a,b) and inside(b,c),
            "three_inside_up":shape("bullish_harami",q[:2]) and c.up and c.close>a.high,
            "three_inside_down":shape("bearish_harami",q[:2]) and c.down and c.close<a.low,
        }[name]
    a,*pull,b=q
    within=all(a.low<=x.low<=x.high<=a.high and x.body<=.5*a.body for x in pull)
    if direction=="bullish":
        return a.up and big(a) and within and all(x.down for x in pull) and b.up and big(b) and b.close>a.high
    return a.down and big(a) and within and all(x.up for x in pull) and b.down and big(b) and b.close<a.low

@dataclass(frozen=True,slots=True)
class Observation:
    pattern: str
    direction: str
    formed_at: datetime
    available_at: datetime
    trend_before: str
    range_high: float
    range_low: float
    context_level: str
    above_prior_volume: bool | None
    confirmation: str
    version: str=RULE_VERSION
    research_only: bool=True
    trade_authorized: bool=False

def observations(bars, *, as_of, minutes, confirm=False):
    """Latest formation or one-bar-later confirmation; no intrabar or future fills."""
    validate(bars,as_of,minutes)
    if type(confirm) is not bool:raise ValueError("invalid confirmation mode")
    if confirm and len(bars)<2:return ()
    end=bars[:-1] if confirm else bars
    out=[]
    for name,(n,direction,_) in PATTERNS.items():
        if not shape(name,end):continue
        formation=end[-n:];prior=end[:-n]
        hi=max(c.high for c in formation);lo=min(c.low for c in formation)
        # Prior range is a descriptive proximity flag, not a confirmed support/resistance.
        level="unknown"
        if len(prior)>=5:
            old=prior[-10:];tol=.15*(max(c.high for c in old)-min(c.low for c in old))
            ns=abs(lo-min(c.low for c in old))<=tol
            nr=abs(hi-max(c.high for c in old))<=tol
            level="both" if ns and nr else "support_proximity" if ns else "resistance_proximity" if nr else "neither"
        vol=None
        if len(prior)>=5 and all(c.volume is not None for c in prior[-5:]+formation):
            vol=sum(c.volume for c in formation)/n>sum(c.volume for c in prior[-5:])/5
        conf="pending"
        if confirm:
            c=bars[-1]
            conf=("up_break" if c.close>hi else "down_break" if c.close<lo else "no_break")
            if direction=="bullish" and conf!="up_break" or direction=="bearish" and conf!="down_break":
                conf="not_confirmed"
        out.append(Observation(name,direction,formation[-1].close_time,bars[-1].close_time,
                               trend(prior),hi,lo,level,vol,conf))
    return tuple(out)
