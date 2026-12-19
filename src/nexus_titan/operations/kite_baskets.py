"""Bounded synthetic NFO basket replay. All-or-none fills are a modelling assumption.

No order gateway. Same underlying, expiry and equal units per leg. Indicative
margin without offsets. Expiry envelopes exclude settlement costs and taxes.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal as D, localcontext, Context
from threading import RLock
from contextlib import closing
import sqlite3
import json
import re

from nexus_titan.data.kite_readonly import _aware, parse_instruments
from nexus_titan.data.kite_stream import decode_full
from nexus_titan.derivatives.chain_and_settlement import estimate_span_elm_margin
from nexus_titan.operations.kite_paper_preview import preview_option_fill
from nexus_titan.operations.kite_portfolio import require, FRESH, digest
from nexus_titan.risk.portfolio_risk import PortfolioRiskConfig, DEFAULT_INSTRUMENT_SPECS
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore

# Keys supplied in ascending strike order. Straddle PE precedes CE.
SHAPES = {
    "bull_call": (("CE",1),("CE",-1)),
    "bear_call": (("CE",-1),("CE",1)),
    "bull_put": (("PE",1),("PE",-1)),
    "bear_put": (("PE",-1),("PE",1)),
    "long_straddle": (("PE",1),("CE",1)),
    "long_strangle": (("PE",1),("CE",1)),
    "iron_condor": (("PE",1),("PE",-1),("CE",-1),("CE",1)),
    "iron_fly": (("PE",1),("PE",-1),("CE",-1),("CE",1)),
}


def _json(data):
    return json.dumps(data, sort_keys=True, separators=(",",":"), allow_nan=False)


def _plan(master, shape, keys, lots):
    require(type(shape) is str and shape in SHAPES, "Unsupported basket")
    spec = SHAPES[shape]
    require(type(keys) in (list,tuple) and len(keys)==len(spec)
            and len(set(keys))==len(keys), "Missing or repeated leg")
    contracts = [master.resolve(k) for k in keys]
    first = contracts[0]
    require(first.underlying in ("NIFTY","BANKNIFTY"), "Index options only")
    for c,(kind,_) in zip(contracts,spec):
        require(c.kind==kind and c.expiry==first.expiry and c.lot_size==first.lot_size
                and c.underlying==first.underlying,"Mismatched contract terms")
    k = [c.strike for c in contracts]
    if shape=="long_straddle":
        valid=k[0]==k[1]
    elif shape=="iron_fly":
        valid=k[0]<k[1]==k[2]<k[3]
    else:
        valid=all(a<b for a,b in zip(k,k[1:]))
    require(valid,"Invalid strike ordering")
    limits = DEFAULT_INSTRUMENT_SPECS[first.underlying]
    require(type(lots) is int and 0<lots<=limits.max_lots_per_trade and
            lots*first.lot_size<=limits.freeze_quantity,"Synthetic lot or freeze limit")
    return [(c,side) for c,(_,side) in zip(contracts,spec)],lots*first.lot_size


def _expiry_value(legs, units, flow, spot):
    return flow+sum(side*units*max(D(0),spot-c.strike if c.kind=="CE"
                                  else c.strike-spot) for c,side in legs)


def _envelope(legs, units, flow):
    # Piecewise-linear expiry P&L. Evaluate every kink and the right tail.
    points=sorted({D(0), *(c.strike for c,_ in legs)})
    tail=sum(side for c,side in legs if c.kind=="CE")*units
    require(tail>=0,"Uncovered call exposure")
    values=[_expiry_value(legs,units,flow,x) for x in points]
    roots=set()
    for x,y,u,v in zip(points,points[1:],values,values[1:]):
        if u==0:
            roots.add(x)
        if u*v<0:
            roots.add(x-u*(y-x)/(v-u))
    if values[-1]==0:
        roots.add(points[-1])
    elif tail and values[-1]<0:
        roots.add(points[-1]-values[-1]/tail)
    return dict(loss=max(D(0),-min(values)), profit=None if tail else max(values),
                breakevens=sorted(roots))


def _margin(legs, units, quotes, spot):
    total=D(0)
    for c,side in legs:
        q=quotes[c.key]
        margin=estimate_span_elm_margin(underlying_spot=float(spot),quantity=units,
            instrument_type="OPTIONS_SHORT" if side<0 else "OPTIONS_LONG",
            option_premium=float(q.ask),strike=float(c.strike),option_type=c.kind)
        total+=D(str(margin.total_margin_blocked))
    return total


def _fills(legs, units, quotes, decision, now, direction, bps):
    flow=fees=D(0)
    details=[]
    for c,side in legs:
        action="BUY" if side*direction>0 else "SELL"
        f=preview_option_fill(quotes[c.key],side=action,units=units,
                              decision_time=decision,review_time=now,slippage_bps=bps)
        if f.units!=units:
            return None
        fees+=f.indicative_cost
        flow-=side*direction*units*f.estimated_price+f.indicative_cost
        details.append(dict(key=c.key,action=action,price=str(f.estimated_price),
                            fee=str(f.indicative_cost),units=units))
    return flow,fees,details


class BasketReplay:
    """One synthetic session. Each event carries synchronized full quotes for all open legs."""

    def __init__(self, raw_master, day, capital, *, slippage_bps=0, database=None):
        require(type(capital) is int and 0<capital<=10**9 and type(slippage_bps) is int
                and 0<=slippage_bps<=100,"Invalid scenario")
        self.master=parse_instruments(raw_master,day,synthetic=True)
        self.capital=D(capital)
        self.bps=slippage_bps
        self.pin=digest(_json(["basket-v1",self.master.sha256,str(day),capital,slippage_bps]))
        self._events={}
        self._lock=RLock()
        self.database=database
        if database is not None:
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS basket_meta (id INTEGER PRIMARY KEY, tip TEXT)")
                db.execute("CREATE TABLE IF NOT EXISTS basket_log (seq INTEGER PRIMARY KEY, raw TEXT)")
                db.execute("INSERT OR IGNORE INTO basket_meta VALUES (1,?)",(self.pin,))
            self.report()

    def submit(self, event_id, action, position, frame, decision, received, spots, *,
               shape=None, keys=(), lots=1):
        require(type(frame) is bytes and 188<=len(frame)<=2+16*186,"Invalid fixture")
        require(all(type(v) is str and re.fullmatch("[A-Za-z0-9_-]{1,64}",v)
                    for v in (event_id,position)), "Invalid identifier")
        require(action in ("OPEN","MARK","CLOSE"),"Unknown action")
        require(type(spots) is dict and all(type(v) is int and 0<v<=10**8
                for v in spots.values()),"Supply synthetic spots in paise")
        if action!="OPEN":
            require(not keys and shape is None and lots==1,"Unexpected close or mark terms")
        event=_json(dict(id=event_id,action=action,position=position,frame=frame.hex(),
                         decision=_aware(decision).isoformat(),received=_aware(received).isoformat(),
                         spots=spots,shape=shape,keys=keys,lots=lots))
        require(len(event)<16000,"Event too large")
        return self._commit(event)

    def report(self):
        return self._commit(None)

    def _commit(self,new):
        with self._lock:
            if self.database is None:
                return self._advance(dict(self._events),new,None)
            with closing(sqlite3.connect(self.database,timeout=20)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                events={}
                tip=self.pin
                for seq,raw in db.execute("SELECT seq,raw FROM basket_log ORDER BY seq LIMIT 501"):
                    eid=json.loads(raw)["id"]
                    require(seq==len(events)+1 and seq<=500 and eid not in events,"Invalid sequence")
                    events[eid]=raw
                    tip=digest(tip+raw)
                require(db.execute("SELECT tip FROM basket_meta WHERE id=1").fetchone()==(tip,),
                        "Journal or configuration mismatch")
                return self._advance(events,new,db)

    def _advance(self,events,new,db):
        if new:
            eid=json.loads(new)["id"]
            require(eid not in events or events[eid]==new,"Retry conflict")
            if eid not in events:
                require(len(events)<500,"Replay full")
                events[eid]=new
                if db is not None:
                    db.execute("INSERT INTO basket_log VALUES (?,?)",(len(events),new))
        report=self._run(events)
        if db is not None and new:
            db.execute("UPDATE basket_meta SET tip=? WHERE id=1",(report["tip"],))
        if db is None:
            self._events=events
        return report

    def _run(self,events):
        with localcontext(Context(prec=38)):
            return self._replay(events)

    def _replay(self,events):
        from datetime import datetime
        policy=PortfolioRiskConfig()
        cash=peak=self.capital
        fees=realized=drawdown=reserved=D(0)
        equity=cash
        active,closed,history={},[],[]
        used=set()
        losses=0
        last=None
        tip=self.pin
        for raw in events.values():
            tip=digest(tip+raw)
            e=json.loads(raw)
            now=datetime.fromisoformat(e["received"])
            decision=datetime.fromisoformat(e["decision"])
            require(decision.date()==self.master.date and decision<now and now-decision<=FRESH
                    and (last is None or last<=decision),"Noncausal event")
            last=now
            ticks=decode_full(bytes.fromhex(e["frame"]),self.master,now)
            quotes={t.quote.contract.key:t.quote for t in ticks}
            require(len(quotes)==len(ticks) and len({q.source_time for q in quotes.values()})==1
                    and all(q.source_time>decision for q in quotes.values()),"Unsynchronized legs")
            pid=e["position"]
            opening=e["action"]=="OPEN"
            required={c.key for p in active.values() for c,_ in p["legs"]}
            if opening:
                require(pid not in used and not required.intersection(e["keys"]),"Overlapping position")
                legs,units=_plan(self.master,e["shape"],e["keys"],e["lots"])
                required.update(e["keys"])
            else:
                require(pid in active,"No open position")
                legs,units=active[pid]["legs"],active[pid]["units"]
            require(required==set(quotes),"Missing or extra quote")
            require(set(e["spots"])=={q.contract.underlying for q in quotes.values()},"Missing spot")
            def reserve(ls,n):
                return _margin(ls,n,quotes,D(e["spots"][ls[0][0].underlying])/100)
            def mark():
                market=sum(sign*p["units"]*(quotes[c.key].bid if sign>0 else quotes[c.key].ask)
                           for p in active.values() for c,sign in p["legs"])
                margin=sum((max(p["loss"],reserve(p["legs"],p["units"])) for p in active.values()),D(0))
                return cash+market,margin
            equity,reserved=mark()
            peak=max(peak,equity)
            dd=100*(peak-equity)/peak
            drawdown=max(drawdown,dd)
            status="MARK"
            if e["action"]!="MARK":
                filled=_fills(legs,units,quotes,decision,now,1 if opening else -1,self.bps)
                if filled is None:
                    status="NO_FILL"
                elif opening:
                    flow,cost,details=filled
                    env=_envelope(legs,units,flow)
                    margin=max(env["loss"],reserve(legs,units))
                    budget=min(self.capital+realized,equity)
                    if (budget<=0 or len(active)>=policy.max_concurrent_positions
                            or -realized*100>=self.capital*D(str(policy.daily_loss_limit_pct))
                            or losses>=policy.consecutive_loss_limit or dd>=D(str(policy.max_drawdown_limit_pct))):
                        status="RISK_VETO"
                    elif env["loss"]*100>budget*D(str(policy.max_risk_per_trade_pct)):
                        status="LOSS_LIMIT"
                    elif ((sum(p["loss"] for p in active.values())+env["loss"])*100
                          >= self.capital*D(str(policy.daily_loss_limit_pct))+min(D(0),realized)*100):
                        status="AGGREGATE_LOSS_VETO"
                    elif (reserved+margin+cost)*100>budget*D(str(policy.max_portfolio_exposure_pct)):
                        status="MARGIN_VETO"
                    else:
                        used.add(pid)
                        active[pid]=dict(legs=legs,units=units,flow=flow,fees=cost,shape=e["shape"],
                                         opened=e["received"],entries=details,**env)
                        status="OPENED"
                else:
                    flow,cost,details=filled
                    p=active.pop(pid)
                    net=p["flow"]+flow
                    realized+=net
                    losses=losses+1 if net<0 else 0
                    closed.append(dict(position=pid,shape=p["shape"],net=str(net),
                                       fees=str(cost+p["fees"]),entries=p["entries"],exits=details,
                                       opened=p["opened"],closed=e["received"],close_tip=tip))
                    status="CLOSED"
                if status in ("OPENED","CLOSED"):
                    cash+=flow
                    fees+=cost
            equity,reserved=mark()
            peak=max(peak,equity)
            drawdown=max(drawdown,100*(peak-equity)/peak)
            require(cash==self.capital+realized+sum(p["flow"] for p in active.values()),"Cash mismatch")
            history.append(dict(event=e["id"],status=status,position=pid,equity=str(equity),
                                margin=str(reserved),margin_deficit=reserved>equity))
        positions={k:dict(shape=p["shape"],entries=p["entries"],expiry_loss=str(p["loss"]),
                          expiry_profit=None if p["profit"] is None else str(p["profit"]),
                          breakevens=[str(v) for v in p["breakevens"]]) for k,p in active.items()}
        # Only aggregate terminal payoffs within the same underlying and expiry.
        stress=[]
        groups={}
        for pid,p in active.items():
            contract=p["legs"][0][0]
            groups.setdefault((contract.underlying,contract.expiry),[]).append(p)
        for (symbol,expiry),baskets in sorted(groups.items()):
            grid={D(0),*(c.strike for p in baskets for c,_ in p["legs"])}
            spot=D(e["spots"][symbol])/100
            grid.update(spot*D(bp)/10000 for bp in (8000,9000,9500,10000,10500,11000,12000))
            curve=[]
            for s in sorted(grid):
                pnl=sum(_expiry_value(p["legs"],p["units"],p["flow"],s) for p in baskets)
                curve.append(dict(spot=str(s),pnl=str(pnl)))
            stress.append(dict(underlying=symbol,expiry=expiry.isoformat(),points=curve,
                               expiry_loss=str(max(D(0),-min(D(row["pnl"]) for row in curve)))))
        return dict(tip=tip,history=history,positions=positions,closed=closed,cash=str(cash),
                    expiry_stress=stress,standalone_loss_sum=str(sum(p["loss"] for p in active.values())),
                    equity=str(equity),reserved=str(reserved),fees=str(fees),realized=str(realized),
                    unrealized=str(equity-self.capital-realized),drawdown_pct=str(drawdown),
                    synthetic=True,official_margin_verified=False,paper_order_authorized=False,
                    live_trading_authorized=False,broker_orders_transmitted=0)

    def observe(self,store,*,expected_tip):
        require(type(store) is LearningStore,"Invalid store")
        report=self.report()
        require(report["tip"]==expected_tip,"Stale report")
        records=[LearningRecord("basket:"+trade["close_tip"],"synthetic-basket-v1",
                  _json(trade),"SYNTHETIC_BASKET",trade["closed"],0.0,self.pin,
                  ("synthetic","review-only",trade["shape"])) for trade in report["closed"]]
        return store.add_learnings_once(records) if records else 0
