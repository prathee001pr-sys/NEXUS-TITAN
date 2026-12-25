"""Offline synthetic NFO chain review. No network, orders or promotion.

One paired strike window, one expiry. Midpoint European estimates with zero
carry and rate, ACT/365, 15:30 IST synthetic expiry. Percentile refers only
to preceding samples in this window. PCR and pain are window statistics.
"""
from dataclasses import dataclass
from datetime import datetime, time
from math import isfinite
from statistics import median
from struct import unpack_from

from nexus_titan.data.kite_readonly import IST, MarketDataDenied, _aware
from nexus_titan.data.kite_stream import decode_full
from nexus_titan.intelligence.consensus import ConsensusEngine, Decision, SignalProposal
from nexus_titan.intelligence.market_state import MarketStateBuilder
from nexus_titan.operations.kite_baskets import BasketReplay, _json, _plan
from nexus_titan.operations.kite_portfolio import FRESH, digest, require
from nexus_titan.operations.stage130_greeks_iv import estimate_option, implied_volatility
from nexus_titan.risk.portfolio_risk import PortfolioRiskConfig


@dataclass(frozen=True)
class Sample:
    received: datetime
    spot_paise: int  # synthetic spot sampled at the same exchange timestamp
    frame: bytes


def _chain(master, sample):
    require(type(sample) is Sample and type(sample.spot_paise) is int
            and 0 < sample.spot_paise <= 10**8, "Invalid synthetic spot")
    spot = sample.spot_paise / 100
    now = _aware(sample.received)
    ticks = decode_full(sample.frame, master, now)
    require(master.synthetic and 6 <= len(ticks) <= 80, "Need 3 to 40 paired strikes")
    first = ticks[0].quote.contract
    stamp = ticks[0].quote.source_time
    expiry = datetime.combine(first.expiry, time(15, 30), IST)
    years = (expiry - stamp).total_seconds() / (365 * 86400)
    require(first.underlying in ("NIFTY", "BANKNIFTY") and 0 < years <= 10
            and time(9, 15) <= stamp.time() <= now.time() < time(15, 30), "Invalid session")
    by_pair, rows, packets = {}, {}, {}
    for i, tick in enumerate(ticks):
        q = tick.quote
        c = q.contract
        require(c.kind in ("PE", "CE") and c.expiry == first.expiry
                and c.underlying == first.underlying and c.lot_size == first.lot_size
                and c.key not in rows and (c.kind, c.strike) not in by_pair
                and q.source_time == stamp and q.ask > q.bid > 0, "Inconsistent chain")
        by_pair[c.kind, c.strike] = c.key
        offset = 2 + i * 186
        packets[c.key] = sample.frame[offset:offset+186]
        oi = unpack_from(">i", packets[c.key], 50)[0]
        require(oi >= 0, "Negative OI")
        mid = float((q.bid + q.ask) / 2)
        args = dict(spot=spot, strike=float(c.strike), years=years, rate=0., side=c.kind)
        try:
            iv = implied_volatility(market_price=mid, **args)
        except (ValueError, OverflowError) as exc:
            raise MarketDataDenied("Price outside synthetic model") from exc
        g = estimate_option(volatility=iv, **args)
        require(abs(g.price-mid) <= 1e-5 and g.vega_per_vol_point > 1e-8, "Unstable IV")
        rows[c.key] = dict(kind=c.kind, strike=float(c.strike), oi=oi, mid=mid,
                           volume=tick.volume, depth=min(q.bid_qty, q.ask_qty),
                           spread_bps=10000*float(q.ask-q.bid)/mid, iv=iv,
                           delta=g.delta, gamma=g.gamma, theta_day=g.theta_per_day,
                           vega_point=g.vega_per_vol_point)
    strikes = sorted({k for _, k in by_pair})
    require(len(rows) == 2*len(strikes) and float(strikes[0]) < spot < float(strikes[-1]),
            "Incomplete or unbracketed chain")
    calls, puts = [[by_pair[side, k] for k in strikes] for side in ("CE", "PE")]
    call_oi, put_oi = (sum(rows[k]["oi"] for k in group) for group in (calls, puts))
    require(call_oi and put_oi, "Insufficient OI")
    def payout(k):
        return sum(r["oi"] * max(0, (float(k)-r["strike"])*(1 if r["kind"]=="CE" else -1))
                   for r in rows.values())
    atm = min(range(len(strikes)), key=lambda i: abs(float(strikes[i])-spot))
    return dict(rows=rows, atm_iv=(rows[calls[atm]]["iv"]+rows[puts[atm]]["iv"])/2,
                pcr=put_oi/call_oi, max_pain=float(min(strikes, key=payout)),
                symbol=first.underlying, expiry=first.expiry.isoformat(), spot=spot,
                stamp=stamp, now=now, years=years, packets=packets, calls=calls, puts=puts,
                lot=first.lot_size)


def _vote(prev, cur, lots, occupied):
    a, b = prev["spot"], cur["spot"]
    rows, before = cur["rows"], prev["rows"]
    def change(k):
        return rows[k]["mid"] - before[k]["mid"]
    pairs = list(zip(cur["calls"], cur["puts"]))
    flow = median(change(c)-change(p) for c, p in pairs)
    state = MarketStateBuilder(max_age_seconds=5).build(
        exchange="NFO", symbol=cur["symbol"], interval="snapshot",
        event_time=cur["stamp"], ingest_time=cur["now"],
        price_volume=dict(open=a, close=b, low=min(a,b), high=max(a,b),
                          volume=sum(r["volume"]-before[k]["volume"] for k,r in rows.items())),
        regime={"window":"two samples"}, options_flow={"paired_change":flow},
        context={"synthetic":True}, provenance={"source_id":"synthetic-chain"})
    def proposal(role, move):
        action = "BUY" if move > 0 else "SELL" if move < 0 else "HOLD"
        return SignalProposal(role, action, f"{role} move {move:.8g}", role, "next sample")
    votes = [proposal("spot", b-a), proposal("paired_premiums", flow)]
    result = ConsensusEngine().evaluate(state, votes, expected_roles=("spot","paired_premiums"))
    review = dict(consensus=result.decision.value, reasons=result.reasons,
                  votes={x.specialist_id:x.action for x in votes}, confidence=result.confidence_label)
    if result.decision != Decision.TRADE_CANDIDATE:
        return dict(review, status="HOLD")
    bullish = result.action == "BUY"
    keys = cur["calls" if bullish else "puts"]
    candidates = []
    for lo, hi in zip(keys, keys[1:]):
        if any(k in occupied or not _liquid(rows[k], cur["lot"]*lots) for k in (lo,hi)):
            continue
        long = rows[lo if bullish else hi]
        candidates.append((abs(abs(long["delta"])-.5), rows[lo]["spread_bps"]+rows[hi]["spread_bps"], lo,hi))
    if not candidates:
        return dict(review, status="NO_LIQUID_PAIR")
    _, _, lo, hi = min(candidates)
    return dict(review, status="PROPOSED", keys=[lo,hi],
                shape="bull_call" if bullish else "bear_put")


def _liquid(row, units):
    # Synthetic research filters, not changes to the account policy.
    return row["depth"] >= units and row["oi"] >= units and row["spread_bps"] <= 500


def _risk(cur, positions, capital):
    """Full midpoint reprice on a spot/vol grid. No cross-expiry netting."""
    exposures = dict.fromkeys(("delta","gamma","theta_day","vega_point"), 0.)
    shocks = {(s,v):0. for s in (-5,0,5) for v in (-10,0,10)}
    for key, signed in positions.items():
        r = cur["rows"][key]
        for metric in exposures:
            exposures[metric] += signed*r[metric]
        for s, v in shocks:
            price = estimate_option(spot=cur["spot"]*(1+s/100), strike=r["strike"],
                                    side=r["kind"], years=cur["years"], rate=0.,
                                    volatility=max(.0001, min(5., r["iv"]+v/100))).price
            shocks[s,v] += signed*(price-r["mid"])
    grid = [dict(spot_pct=s, iv_points=v, pnl=x) for (s,v),x in shocks.items()]
    worst = max(0., -min(shocks.values()))
    limit = capital*PortfolioRiskConfig().max_risk_per_trade_pct/100
    require(all(map(isfinite, (*exposures.values(), *shocks.values()))), "Invalid risk")
    return dict(greeks=exposures, scenarios=grid, stress_loss=worst, stress_limit=limit,
                veto=worst >= limit)


def _packet(cur, keys):
    return len(keys).to_bytes(2,"big")+b"".join(cur["packets"][k] for k in sorted(keys))


def _regime(spots):
    """Fixed synthetic thresholds, last four observed points only."""
    window = spots[-4:]
    changes = [b-a for a,b in zip(window,window[1:])]
    if any(abs(dx) >= a*.02 for a,dx in zip(window,changes)):
        return "SHOCK"
    if len(window) < 4:
        return "WARMUP"
    distance = window[-1]-window[0]
    travel = sum(map(abs,changes))
    if abs(distance) < window[0]*.002 or abs(distance) < .75*travel:
        return "RANGE"
    return "UP" if distance > 0 else "DOWN"


def review_chain(raw_master, samples, *, capital, lots=1, slippage_bps=0,
                 close_from=None, observation_store=None, regime_filter=False,
                 minute_closes=None, halt_at=None, loss_budget=None, edge_model=None):
    """Replay rolling one-step proposals in a fresh synthetic book, never a user ledger.

    First two samples establish a decision. Each later sample can fill only
    the previous proposal. Optional close_from is a predeclared zero-based
    exit phase, attempting one FIFO close per tick. A failed exit stays open.
    Optional observations are recorded only after full reconciliation.
    """
    require(type(samples) in (list,tuple) and 3 <= len(samples) <= 64
            and type(samples[0]) is Sample and type(lots) is int and lots > 0, "Bad window")
    require(close_from is None or type(close_from) is int and 3 <= close_from < len(samples),
            "Invalid exit boundary")
    require(type(regime_filter) is bool, "Invalid filter")
    require(halt_at is None or type(halt_at) is int and 0 <= halt_at < len(samples),
            "Invalid synthetic halt")
    require(loss_budget is None or type(loss_budget) is int and 0 < loss_budget <= capital,
            "Invalid synthetic budget")
    if minute_closes is not None:
        from nexus_titan.operations.kite_timeframes import align
        minute_closes = tuple(minute_closes)
        require(regime_filter, "Timeframes require regime filter")
    if edge_model is not None:
        from nexus_titan.operations.kite_edge import FrozenEdge, assess
        require(type(edge_model) is FrozenEdge and lots == 1 and regime_filter
                and close_from == 6 and loss_budget == 200 and minute_closes is None
                and capital == 20000 and slippage_bps in (25, 75), "Unmatched cost model")
        require(_aware(samples[0].received) > edge_model.cutoff, "Training overlap")
    spots = []
    book = BasketReplay(raw_master, _aware(samples[0].received).date(), capital,
                        slippage_bps=slippage_bps)
    previous = pending = None
    held, history, ivs = {}, [], []
    report = book.report()
    for i, sample in enumerate(samples):
        cur = _chain(book.master, sample)
        rows = cur["rows"]
        if previous:
            before = previous["rows"]
            require(rows.keys()==before.keys() and previous["now"] < cur["stamp"]
                    and cur["now"]-previous["now"] <= FRESH
                    and all(r["volume"] >= before[k]["volume"] for k,r in rows.items()),
                    "Gap, reset or changed universe")
            for key, row in rows.items():
                row["oi_change"] = row["oi"] - before[key]["oi"]
        event = dict(timestamp=cur["stamp"].isoformat(), spot=cur["spot"], pcr=cur["pcr"],
                     max_pain=cur["max_pain"], atm_iv=cur["atm_iv"],
                     iv_percentile=100*sum(v<=cur["atm_iv"] for v in ivs)/len(ivs) if ivs else None,
                     prior_samples=len(ivs))
        ivs.append(cur["atm_iv"])
        if regime_filter:
            spots.append(cur["spot"])
            event["regime"] = _regime(spots)
        if minute_closes is not None:
            event["frames"] = align(cur["symbol"], cur["stamp"], minute_closes)
        stopped = halt_at is not None and i >= halt_at
        if stopped:
            event["halted"] = True
        exiting = stopped or (close_from is not None and i >= close_from)
        if exiting and held:
            pid = next(iter(report["positions"]))
            entries = report["positions"][pid]["entries"]
            report = book.submit(str(i),"CLOSE",pid,_packet(cur,held),previous["now"],
                                 cur["now"],{cur["symbol"]:sample.spot_paise})
            event["result"] = report["history"][-1]["status"]
            if event["result"] == "CLOSED":
                for leg in entries:
                    del held[leg["key"]]
        elif stopped:
            event["result"] = "HALTED"
        elif pending:
            keys = pending["keys"]
            legs, n = _plan(book.master, pending["shape"], keys, lots)
            proposed = {**held, **{c.key:sign*n for c,sign in legs}}
            risk = _risk(cur, proposed, capital)
            event["proposed_risk"] = risk
            if edge_model is not None:
                event["edge"] = assess(edge_model, pending["shape"], i, book, sample,
                                       previous["now"], cur, legs, n)
            if regime_filter and event["regime"] != pending["regime"]:
                event["result"] = "REGIME_VETO"
            elif minute_closes is not None and event["frames"]["direction"] != pending["regime"]:
                event["result"] = "TIMEFRAME_VETO"
            elif not all(_liquid(rows[k], n) for k in keys):
                event["result"] = "LIQUIDITY_VETO"
            elif loss_budget is not None and not _within_budget(
                    book, report, sample, previous["now"], cur, legs, n, loss_budget):
                event["result"] = "BUDGET_VETO"
            elif risk["veto"]:
                event["result"] = "STRESS_VETO"
            elif edge_model is not None and event["edge"]["status"] != "ALLOW":
                event["result"] = "COST_VETO"
            else:
                report = book.submit(str(i), "OPEN", str(i), _packet(cur,proposed), previous["now"],
                                     cur["now"], {cur["symbol"]:sample.spot_paise},
                                     shape=pending["shape"], keys=keys, lots=lots)
                event["result"] = report["history"][-1]["status"]
                if event["result"] == "OPENED":
                    held = proposed
        if held and event.get("result") in (None, "LIQUIDITY_VETO", "STRESS_VETO", "REGIME_VETO",
                                                  "TIMEFRAME_VETO", "BUDGET_VETO", "COST_VETO"):
            data = _packet(cur,held)
            report = book.submit(str(i),"MARK",next(iter(report["positions"])),data,
                                 previous["now"],cur["now"],{cur["symbol"]:sample.spot_paise})
        event["portfolio_risk"] = _risk(cur, held, capital)
        pending = None
        if previous and not stopped and (close_from is None or i+1 < close_from):
            decision = _vote(previous,cur,lots,held)
            if regime_filter:
                decision["regime"] = event["regime"]
                allowed = {"UP":"bull_call","DOWN":"bear_put"}.get(event["regime"])
                if decision["status"] == "PROPOSED" and decision["shape"] != allowed:
                    decision["status"] = "REGIME_HOLD"
            if minute_closes is not None and decision["status"]=="PROPOSED":
                if event["frames"]["direction"] != decision["regime"]:
                    decision["status"] = "TIMEFRAME_HOLD"
            event["decision"] = decision
            if decision["status"] == "PROPOSED":
                pending = decision
        history.append(event)
        previous = cur
    body = dict(schema="synthetic-chain-review.v1", symbol=cur["symbol"], expiry=cur["expiry"],
                input_digest=digest(_json([book.pin,lots,close_from,[(s.received.isoformat(),s.spot_paise,
                                                          digest(s.frame.hex())) for s in samples]])),
                history=history, last_chain=rows, portfolio=report, synthetic=True,
                strategy_promotion_authorized=False, independent_evidence_count=0,
                broker_orders_transmitted=0, live_trading_authorized=False, paper_order_authorized=False)
    if regime_filter:
        body["schema"] = "synthetic-regime-review.v1"
        body["input_digest"] = digest("regime-v1:"+body["input_digest"])
    if minute_closes is not None or halt_at is not None or loss_budget is not None:
        body["schema"] = "synthetic-guarded-review.v1"
        body["input_digest"] = digest(_json([body["input_digest"],halt_at,loss_budget,
                                            [e.get("frames") for e in history]]))
    if edge_model is not None:
        body["schema"] = "synthetic-cost-review.v1"
        body["input_digest"] = digest(_json([body["input_digest"], edge_model.pin]))
    receipt = dict(body=body, sha256=digest(_json(body)))
    if observation_store is not None:
        require(not held and report["closed"], "No fully closed session")
        receipt["added"] = book.observe(observation_store,expected_tip=report["tip"])
    return receipt

def _within_budget(book, report, sample, decision, cur, legs, units, budget):
    """Reserve stand-alone expiry losses without netting, including entry costs."""
    from decimal import Decimal
    from nexus_titan.operations.kite_baskets import _fills, _envelope
    ticks = decode_full(sample.frame, book.master, cur["now"])
    quotes = {t.quote.contract.key:t.quote for t in ticks}
    fills = _fills(legs, units, quotes, decision, cur["now"], 1, book.bps)
    if fills is None:
        return False
    additional = _envelope(legs, units, fills[0])["loss"]
    return additional + Decimal(report["standalone_loss_sum"]) <= budget
