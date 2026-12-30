"""Bounded, causal trade-print research; never infer aggressor from candles or quotes."""
from dataclasses import dataclass
from datetime import datetime,timedelta
from collections import defaultdict

VERSION="415.1"
MAX_PRINTS=20000
MAX_PRICE_SPAN_TICKS=10000
ORIGINS=("SYNTHETIC","DECLARED_PROVIDER_TRADE_PRINTS")

def aware(x):
    return isinstance(x,datetime) and x.utcoffset() is not None

def integer(x,lo,hi):
    return type(x) is int and lo<=x<=hi

@dataclass(frozen=True,slots=True)
class TradePrint:
    contract: str
    sequence: int
    event_at: datetime
    received_at: datetime
    price_paise: int
    quantity: int
    aggressor: str

    def __post_init__(self):
        if not isinstance(self.contract,str) or not 1<=len(self.contract.strip())<=100:
            raise ValueError("contract required")
        if not integer(self.sequence,1,2**63-1) or not integer(self.price_paise,1,10**11) or not integer(self.quantity,1,10**9):
            raise ValueError("invalid integer trade fields")
        if not aware(self.event_at) or not aware(self.received_at) or self.received_at<self.event_at:
            raise ValueError("invalid timestamps")
        if self.aggressor not in ("BUY","SELL","UNKNOWN"):
            raise ValueError("explicit aggressor classification required")

@dataclass(frozen=True,slots=True)
class TradeWindow:
    contract: str
    start: datetime
    end: datetime
    sealed_at: datetime
    first_sequence: int
    last_sequence: int
    tick_paise: int
    origin: str
    reference: str
    coverage_declared: bool
    aggressor_source: str

    def __post_init__(self):
        if not isinstance(self.contract,str) or not 1<=len(self.contract.strip())<=100:
            raise ValueError("contract required")
        if not all(aware(t) for t in (self.start,self.end,self.sealed_at)):
            raise ValueError("aware window times required")
        if not self.start<self.end<=self.sealed_at or self.end-self.start>timedelta(hours=8):
            raise ValueError("invalid sealed window")
        if not integer(self.first_sequence,1,2**63-1) or not integer(self.last_sequence,self.first_sequence,2**63-1):
            raise ValueError("invalid sequence bounds")
        if self.last_sequence-self.first_sequence+1>MAX_PRINTS or not integer(self.tick_paise,1,100000):
            raise ValueError("window limit")
        if self.origin not in ORIGINS or not isinstance(self.reference,str) or not 1<=len(self.reference.strip())<=200:
            raise ValueError("trade-print provenance required")
        if self.coverage_declared is not True:
            raise ValueError("coverage not declared")
        if self.aggressor_source not in ("EXPLICIT_PROVIDER","SYNTHETIC","UNAVAILABLE"):
            raise ValueError("no inferred aggression")
        if ((self.aggressor_source=="SYNTHETIC" and self.origin!="SYNTHETIC") or
            (self.aggressor_source=="EXPLICIT_PROVIDER" and self.origin!="DECLARED_PROVIDER_TRADE_PRINTS")):
            raise ValueError("incompatible origin")

def profile_levels(vol,tick):
    """Exact price bins. POC ties lower; contiguous 70% area expands larger adjacent bin, ties lower."""
    low,high=min(vol),max(vol)
    if (high-low)//tick>MAX_PRICE_SPAN_TICKS:raise ValueError("price span limit")
    poc=min(vol,key=lambda p:(-vol[p],p))
    left=right=poc;total=sum(vol.values());area=vol[poc]
    while area*100<total*70:
        below=left-tick if left>low else None
        above=right+tick if right<high else None
        if above is None or (below is not None and vol.get(below,0)>=vol.get(above,0)):
            left=below;area+=vol.get(left,0)
        else:
            right=above;area+=vol.get(right,0)
    return poc,left,right,area

def analyze(window,prints,*,as_of):
    """A closed, declared-complete window; rejects gaps, mixed contracts, unavailable records."""
    if not isinstance(window,TradeWindow) or not aware(as_of) or as_of<window.sealed_at:
        raise ValueError("window unavailable")
    if not isinstance(prints,(tuple,list)) or len(prints)!=window.last_sequence-window.first_sequence+1:
        raise ValueError("sequence coverage mismatch")
    vol=defaultdict(int);buys=defaultdict(int);sells=defaultdict(int);unknown=0
    cvd=[];delta=0;previous=None
    for i,p in enumerate(prints):
        if not isinstance(p,TradePrint) or p.contract!=window.contract or p.sequence!=window.first_sequence+i:
            raise ValueError("invalid, duplicate, missing or mixed print")
        if not window.start<=p.event_at<window.end or p.received_at>window.sealed_at or p.price_paise%window.tick_paise:
            raise ValueError("out of window, late or off tick")
        if previous and (p.event_at<previous.event_at or p.received_at<previous.received_at):
            raise ValueError("time regression")
        previous=p
        if window.aggressor_source=="UNAVAILABLE" and p.aggressor!="UNKNOWN":
            raise ValueError("unsigned source supplied signed field")
        vol[p.price_paise]+=p.quantity
        if p.aggressor=="BUY":
            buys[p.price_paise]+=p.quantity;delta+=p.quantity
        elif p.aggressor=="SELL":
            sells[p.price_paise]+=p.quantity;delta-=p.quantity
        else:unknown+=p.quantity
        cvd.append(delta)
    poc,low,high,area=profile_levels(vol,window.tick_paise)
    total=sum(vol.values());signed=unknown==0 and window.aggressor_source!="UNAVAILABLE"
    prices=[p.price_paise for p in prints]
    displacement=prices[-1]-prices[0];span=max(prices)-min(prices)
    # Fixed hypothesis, not evidence of hidden liquidity or a buy/sell signal.
    absorption=None
    if signed and len(prints)>=4 and total>=100 and abs(delta)*100>=60*total and span<=2*window.tick_paise:
        if delta>0 and displacement<=window.tick_paise:absorption="BUY_PRESSURE_LOW_MOVEMENT"
        if delta<0 and displacement>=-window.tick_paise:absorption="SELL_PRESSURE_LOW_MOVEMENT"
    return dict(version=VERSION,contract=window.contract,origin=window.origin,available_at=window.sealed_at,
                coverage_declared=True,provider_coverage_verified=False,provenance_verified=False,
                trade_count=len(prints),volume=total,unknown_aggressor_volume=unknown,
                signed_flow_available=signed,delta=delta if signed else None,
                cvd=tuple(cvd) if signed else None,buy_volume=sum(buys.values()) if signed else None,
                sell_volume=sum(sells.values()) if signed else None,
                profile=tuple(dict(price_paise=p,volume=vol[p],delta=buys[p]-sells[p] if signed else None) for p in sorted(vol)),
                poc_paise=poc,value_area_low_paise=low,value_area_high_paise=high,value_area_volume=area,
                vwap_paise_ratio=(sum(p*q for p,q in vol.items()),total),
                price_displacement_paise=displacement,price_span_paise=span,
                absorption_hypothesis=absorption,research_only=True,trade_authorized=False,broker_orders=0)
