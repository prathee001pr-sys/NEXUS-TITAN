"""Frozen one-lot estimates for synthetic option spread replays only."""
from collections import Counter
from dataclasses import dataclass, asdict
from datetime import datetime
from decimal import Decimal as D

from nexus_titan.data.kite_readonly import _aware, parse_instruments
from nexus_titan.data.kite_stream import decode_full
from nexus_titan.intelligence.calibration import CalibrationObservation, ProbabilityCalibrator
from nexus_titan.operations.kite_baskets import _fills, _json
from nexus_titan.operations.kite_chain_review import review_chain
from nexus_titan.operations.kite_portfolio import digest, require
from nexus_titan.operations.kite_regime_lab import fixture
from nexus_titan.operations.kite_retest import attribute


@dataclass(frozen=True)
class FrozenEdge:
    cutoff: datetime
    # Key, support, summed midpoint P&L, net wins.
    groups: tuple
    minimum: int = 6
    hurdle_paise: int = 100

    def __post_init__(self):
        _aware(self.cutoff)
        require(type(self.groups) is tuple and type(self.minimum) is int and self.minimum >= 6
                and type(self.hurdle_paise) is int and self.hurdle_paise > 0, "Invalid limits")
        seen = set()
        for row in self.groups:
            require(type(row) is tuple and len(row) == 4, "Invalid group")
            key, count, total, wins = row
            require(key in ("bull_call/4", "bear_put/4", "bull_call/5", "bear_put/5")
                    and key not in seen and type(count) is int and 0 < count <= 48
                    and type(total) is int and abs(total) <= count * 5000
                    and type(wins) is int and 0 <= wins <= count, "Invalid evidence")
            seen.add(key)

    @property
    def pin(self):
        return digest(_json(["edge-v1", self.cutoff.isoformat(), self.groups,
                             self.minimum, self.hurdle_paise]))

    def estimate(self, key, drag):
        require(type(drag) is D and drag.is_finite() and drag >= 0, "Bad cost")
        for group, count, total, wins in self.groups:
            if group == key and count >= self.minimum:
                expected = D(total) / (100 * count)
                return dict(status="ALLOW" if D(total) >= (drag*100+self.hurdle_paise)*count
                            else "BELOW_HURDLE", count=count, gross=str(expected),
                            drag=str(drag), expected_net=str(expected-drag),
                            net_win_probability=(wins+1)/(count+2))
        return dict(status="SPARSE", drag=str(drag))


def assess(model, shape, i, book, sample, decision, cur, legs, units):
    """Estimate both directions at the current book. Never read an exit quote."""
    require(units == 10 and len(legs) == 2 and legs[1][0].strike - legs[0][0].strike == 5
            and cur["stamp"] > model.cutoff, "Unmatched spread or timestamp")
    ticks = decode_full(sample.frame, book.master, cur["now"])
    quotes = {t.quote.contract.key: t.quote for t in ticks}
    flows = [_fills(legs, units, quotes, decision, cur["now"], side, book.bps)
             for side in (1, -1)]
    if any(flow is None for flow in flows):
        return dict(status="NO_DEPTH")
    return model.estimate(f"{shape}/{i}", -sum(flow[0] for flow in flows))


def replay(i, model=None, bps=25):
    raw, samples, path = fixture(i, retest=True)
    r = review_chain(raw, samples, capital=20000, regime_filter=True, loss_budget=200,
                     close_from=6, slippage_bps=bps, edge_model=model)
    body = r["body"]
    book = body["portfolio"]
    require(not book["positions"] and body["synthetic"] and not any(body[k] for k in
            ("broker_orders_transmitted", "paper_order_authorized", "live_trading_authorized",
             "strategy_promotion_authorized")), "Unsafe replay")
    master = parse_instruments(raw, samples[0].received.date(), synthetic=True)
    quotes = {(t.quote.source_time.isoformat(), t.quote.contract.key): t.quote
              for sample in samples for t in decode_full(sample.frame, master, sample.received)}
    closed = [dict(group=t["shape"]+"/"+t["position"], opened=t["opened"], closed=t["closed"],
                   **attribute(t, quotes)) for t in book["closed"]]
    require(sum(D(t["net"]) for t in closed) == D(book["cash"])-20000, "Balance mismatch")
    return dict(index=i, path=path, bps=bps, end=samples[-1].received.isoformat(),
                receipt=r["sha256"], closed=closed, decisions=[
                    dict(index=j, result=e["result"], **e["edge"])
                    for j,e in enumerate(body["history"]) if "edge" in e])


def fit(rows):
    require([r["index"] for r in rows] == list(range(48)), "Expected fit windows 0–47")
    groups = {}
    for r in rows:
        require(r["bps"] == 25 and not r["decisions"], "Unmatched training trial")
        end = fixture(r["index"], retest=True)[1][-1].received
        require(r["end"] == end.isoformat(), "Unexpected training boundary")
        for t in r["closed"]:
            require(datetime.fromisoformat(t["opened"]) < datetime.fromisoformat(t["closed"]) <= end,
                    "Unresolved training outcome")
            values = groups.setdefault(t["group"], [0, 0, 0])
            values[0] += 1
            values[1] += D(t["mid"]) * 100
            values[2] += int(D(t["net"]) > 0)
    return FrozenEdge(end, tuple((k, n, int(total), wins)
                                 for k,(n,total,wins) in sorted(groups.items())))


def summarize(pairs, model):
    baseline = [t for p in pairs for t in p["reference"]["closed"]]
    filtered = [t for p in pairs for t in p["filtered"]["closed"]]
    events = [e for p in pairs for e in p["filtered"]["decisions"]]
    observations = []
    for t in baseline:
        estimate = model.estimate(t["group"], D(0))
        if "net_win_probability" in estimate:
            observations.append(CalibrationObservation(t["opened"], estimate["net_win_probability"],
                                D(t["net"]) > 0, datetime.fromisoformat(t["opened"]),
                                datetime.fromisoformat(t["closed"])))
    report = ProbabilityCalibrator(bin_count=5).evaluate(observations)
    def summary(trades):
        return dict(closed=len(trades), net=str(sum((D(t["net"]) for t in trades), D(0))),
                    wins=sum(D(t["net"]) > 0 for t in trades))
    return dict(reference=summary(baseline), filtered=summary(filtered),
                vetoes=dict(Counter(e["status"] for e in events if e["result"] == "COST_VETO")),
                calibration=asdict(report))


def campaign():
    training = [replay(i) for i in range(48)]
    model = fit(training)
    rows = dict(training=training)
    scores = {}
    for phase, bps in (("test",25), ("stress",75)):
        pairs = [dict(reference=replay(i, bps=bps), filtered=replay(i, model, bps))
                 for i in range(48,96)]
        rows[phase] = pairs
        scores[phase] = summarize(pairs, model)
    body = dict(schema="synthetic-edge.v1", synthetic=True, scores=scores,
                trials=240, model_pin=model.pin, cutoff=model.cutoff.isoformat(),
                groups=model.groups, minimum=model.minimum, hurdle_paise=model.hurdle_paise,
                status="INSUFFICIENT_FILLS" if any(s["filtered"]["closed"] < 6 for s in scores.values())
                else "REVIEW_ONLY", rows_digest=digest(_json(rows)),
                strategy_promotion_authorized=False, weight_change_authorized=False,
                broker_orders_transmitted=0, live_trading_authorized=False,
                paper_order_authorized=False, independent_market_evidence=0)
    return dict(body=body, sha256=digest(_json(body))), rows
