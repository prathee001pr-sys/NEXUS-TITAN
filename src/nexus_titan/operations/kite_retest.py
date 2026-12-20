"""Offline paired trials. No activation, orders, market claims or weight writes."""
from collections import Counter
from decimal import Decimal as D

from nexus_titan.data.kite_readonly import parse_instruments
from nexus_titan.data.kite_stream import decode_full
from nexus_titan.operations.kite_baskets import _json
from nexus_titan.operations.kite_chain_review import review_chain
from nexus_titan.operations.kite_portfolio import digest, require
from nexus_titan.operations.kite_portfolio_lab import context
from nexus_titan.operations.kite_regime_lab import fixture
from nexus_titan.operations.kite_timeframes import errors

# Same size and budget throughout. Each trial has its own fresh synthetic book.
RULES = {"reference": (6, False), "early": (5, False),
         "later": (7, False), "aligned": (6, True), "aligned_early": (5, True)}
COSTS = ("mid", "spread", "slippage", "fees", "net")


def attribute(trade, quotes):
    """Reconstruct a basket from contemporaneous quotes, not closing prices alone."""
    mid = spread = slip = fees = D(0)
    inventory = Counter()
    for when, side in (("opened", "entries"), ("closed", "exits")):
        for leg in trade[side]:
            q = quotes[trade[when], leg["key"]]
            require(leg["action"] in ("BUY", "SELL") and leg["units"] > 0, "Bad leg")
            buy = leg["action"] == "BUY"
            units = leg["units"] * (1 if buy else -1)
            inventory[leg["key"]] += units
            midpoint = (q.ask + q.bid) / 2
            touch = q.ask if buy else q.bid
            adverse = (D(leg["price"]) - touch) * units
            require(adverse >= 0 and D(leg["fee"]) >= 0, "Invalid friction")
            mid -= midpoint * units
            spread += (touch - midpoint) * units
            slip += adverse
            fees += D(leg["fee"])
    net = mid - spread - slip - fees
    require(not any(inventory.values()) and fees == D(trade["fees"])
            and net == D(trade["net"]), "Unreconciled basket")
    return dict(zip(COSTS, map(str, (mid, spread, slip, fees, net))))


def trial(i, name, bps=25):
    require(name in RULES and type(bps) is int and bps in (25, 75), "Unknown experiment")
    boundary, use_frames = RULES[name]
    raw, samples, path = fixture(i, retest=True)
    master = parse_instruments(raw, samples[0].received.date(), synthetic=True)
    symbol = master.contracts[0].underlying
    frames = context(symbol, samples[0]) if use_frames else None
    receipt = review_chain(raw, samples, capital=20000, lots=1, loss_budget=200,
                           close_from=boundary, regime_filter=True, minute_closes=frames,
                           slippage_bps=bps)
    body = receipt["body"]
    book = body["portfolio"]
    require(body["synthetic"] and not book["positions"] and not any(body[k] for k in
            ("broker_orders_transmitted", "paper_order_authorized", "live_trading_authorized",
             "strategy_promotion_authorized")), "Unfinished or unauthorized trial")
    quotes = {(t.quote.source_time.isoformat(), t.quote.contract.key): t.quote
              for sample in samples for t in decode_full(sample.frame, master, sample.received)}
    legs = [attribute(t, quotes) for t in book["closed"]]
    require(sum((D(x["net"]) for x in legs), D(0)) == D(book["cash"]) - 20000,
            "Cash mismatch")
    return dict(index=i, name=name, bps=bps, symbol=symbol, path=path,
                baskets=legs, receipt=receipt["sha256"], votes=errors(body["history"]),
                events=[x["result"] for x in body["history"] if "result" in x])


def totals(rows):
    baskets = [x for r in rows for x in r["baskets"]]
    sums = {k: str(sum((D(t[k]) for t in baskets), D(0))) for k in COSTS}
    votes = Counter()
    paths = Counter()
    for row in rows:
        votes.update(row["votes"])
        paths[row["path"]] += sum((D(x["net"]) for x in row["baskets"]), D(0))
    return dict(**sums, windows=len(rows), closed=len(baskets),
                wins=sum(D(t["net"]) > 0 for t in baskets),
                cost_reversals=sum(D(t["mid"]) > 0 >= D(t["net"]) for t in baskets),
                votes=dict(votes), events=dict(Counter(e for r in rows for e in r["events"])),
                path_net={k: str(v) for k, v in paths.items()})


def select(fit):
    """Prefer net per closed basket. Disallow winning by avoiding all fills."""
    eligible = [k for k in RULES if k != "reference" and fit[k]["closed"] >= 6]
    require(eligible, "No supported challenger")
    return min(eligible, key=lambda k: (-D(fit[k]["net"]) / fit[k]["closed"], k))


def diagnose(scores):
    reasons = []
    for stage in ("fit", "validation", "test", "stress"):
        score = scores[stage]
        if score["closed"] < 6:
            reasons.append(stage + "_sparse")
        if D(score["net"]) <= 0:
            reasons.append(stage + "_nonpositive")
    return reasons


def learn_mask(votes):
    """Fit a shadow abstention rule on directional votes outside warm-up."""
    accepted = []
    for role in ("spot", "paired_premiums"):
        for regime in ("UP", "DOWN", "RANGE", "SHOCK"):
            key = role + "/" + regime
            correct = votes.get(key + "/correct", 0)
            wrong = votes.get(key + "/wrong_way", 0)
            if correct + wrong >= 10 and correct > 2 * wrong:
                accepted.append(key)
    return accepted


def score_mask(votes, accepted):
    result = {}
    for role in ("spot", "paired_premiums"):
        counts = Counter()
        for key, n in votes.items():
            if not key.startswith(role + "/") or "/WARMUP/" in key:
                continue
            group, outcome = key.rsplit("/", 1)
            if outcome in ("correct", "wrong_way"):
                counts[outcome] += n
                if group in accepted:
                    counts["kept_" + outcome] += n
        result[role] = dict(counts)
    return result


def campaign():
    rows = []
    def run(name, start, stop, bps=25):
        batch = [trial(i, name, bps) for i in range(start, stop)]
        rows.extend(batch)
        return totals(batch)
    fit = {name: run(name, 0, 32) for name in RULES}
    choice = select(fit)
    mask = learn_mask(fit["reference"]["votes"])
    frozen = digest(_json([fit, choice, RULES, mask]))
    scores = {}
    for name in ("reference", choice):
        scores[name] = dict(fit=fit[name], validation=run(name, 32, 48),
                            test=run(name, 48, 96), stress=run(name, 48, 96, 75))
    blockers = diagnose(scores[choice])
    if D(scores[choice]["test"]["net"]) <= D(scores["reference"]["test"]["net"]):
        blockers.append("no_test_improvement")
    for phase in ("test", "stress"):
        a, b = scores[choice][phase], scores["reference"][phase]
        if not min(a["closed"], b["closed"]) or D(a["net"]) * b["closed"] <= D(b["net"]) * a["closed"]:
            blockers.append(phase + "_no_per_basket_improvement")
    shadow = {k: score_mask(scores["reference"][k]["votes"], mask) for k in ("validation", "test")}
    body = dict(shadow=shadow, vote_mask=mask, schema="synthetic-retest.v1", synthetic=True, fit=fit, choice=choice,
                frozen=frozen, scores=scores, blockers=blockers, trials=len(rows),
                status="REJECTED" if blockers else "REVIEW_ONLY",
                paper_order_authorized=False, live_trading_authorized=False,
                strategy_promotion_authorized=False, weight_change_authorized=False,
                broker_orders_transmitted=0, independent_market_evidence=0,
                rows_digest=digest(_json(rows)))
    return dict(body=body, sha256=digest(_json(body))), rows
