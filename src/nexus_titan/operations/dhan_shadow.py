"""Retrospective four-leg quote replay. No broker, position or execution interface."""
from datetime import date, datetime, time, timedelta
import json

from nexus_titan.cost.charges import IndianCostConfig, calculate_indian_trade_costs
from nexus_titan.data.dhan_readonly import check

CONFIG = IndianCostConfig(option_brokerage_flat=20)
SLIP = 5  # scenario paise per unit per side
LEGS = ("NIFTY_CE", "NIFTY_PE", "BANKNIFTY_CE", "BANKNIFTY_PE")


def capture(pairs, latest, received):
    rows = {}
    for pair in pairs:
        for key, kind in zip(pair.ids, ("CE", "PE"), strict=True):
            q = latest[key]
            check(q.token == key and q.traded.date() == pair.day)
            rows[pair.symbol+"_"+kind] = dict(
                token=key, lot=pair.lot, expiry=pair.expiry.isoformat(), strike=str(pair.strike),
                bid=q.bid, ask=q.ask, buy_qty=q.buy_qty, sell_qty=q.sell_qty,
                volume=q.volume, traded=q.traded.isoformat())
    return dict(received=received.isoformat(), rows=rows)


def validate(snap):
    rows = snap["rows"]
    check(set(rows) == set(LEGS) and len({r["token"] for r in rows.values()}) == 4)
    now = datetime.fromisoformat(snap["received"])
    check(now.utcoffset() == timedelta(hours=5, minutes=30))
    check(now.weekday() < 5 and time(9, 15) <= now.time() < time(15, 30))
    for key in LEGS:
        row = rows[key]
        for f in ("token", "lot", "bid", "ask", "volume", "buy_qty", "sell_qty"):
            check(type(row[f]) is int and 0 < row[f] < 2**32)
        check(now.date() <= date.fromisoformat(row["expiry"]) <= now.date()+timedelta(days=45))
        check(SLIP < row["bid"] < row["ask"] <= 100000000)
        check(min(row["buy_qty"], row["sell_qty"], row["volume"]) >= row["lot"])
        t = datetime.fromisoformat(row["traded"])
        check(t.utcoffset() == now.utcoffset() and t.date() == now.date())
        check(timedelta(0) <= now-t <= timedelta(seconds=5))
        if key.endswith("_CE"):
            other = rows[key[:-2]+"PE"]
            check(all(row[f] == other[f] for f in ("lot", "expiry", "strike")))
            check(abs(t-datetime.fromisoformat(other["traded"])) <= timedelta(seconds=2))
    return now


def fee(side, px, units):
    charges = calculate_indian_trade_costs(side, px/100, units, "OPTIONS", CONFIG)
    return round(charges.total_charges*100)


def replay(first, last, capital):
    """One lot per leg, flat at end. All money stored in integer paise."""
    check(type(capital) is int and capital > 0)
    start, end = validate(first), validate(last)
    check(start.date() == end.date() and start < end <= start+timedelta(seconds=15))
    debit = credit = costs = slip = gross = 0
    fills = []
    for name in LEGS:
        a, b = first["rows"][name], last["rows"][name]
        check(all(a[f] == b[f] for f in ("token", "strike", "expiry", "lot")))
        check(datetime.fromisoformat(b["traded"]) > start and a["volume"] < b["volume"])
        units = a["lot"]
        buy, sell = a["ask"]+SLIP, b["bid"]-SLIP
        gross += (b["bid"]-a["ask"])*units
        slip += 2*SLIP*units
        for side, px in (("BUY", buy), ("SELL", sell)):
            charge = fee(side, px, units)
            fills.append(dict(leg=name, side=side, units=units, price=px, fees=charge))
            costs += charge
            if side == "BUY":
                debit += px*units + charge
            else:
                credit += px*units - charge
    check(debit <= capital)
    net = gross-slip-costs
    check(credit-debit == net)
    return dict(first=first, last=last, fills=fills, opening=capital, exposure=debit,
                gross=gross, slippage=slip, fees=costs, net=net, closing=capital+net)


def loss_stop(cash, initial, limit):
    check(all(type(value) is int for value in (cash, initial, limit)) and 0 < limit <= initial)
    return cash <= initial-limit


def audit(cycles, initial, limit):
    """Rebuild cash and quantities from saved fills, then compare with quote replay."""
    cash = initial
    last = None
    for cycle in cycles:
        check(not loss_stop(cash, initial, limit))
        if last is not None:
            check(validate(cycle["first"]) > validate(last))
            for k in LEGS:
                a, b = last["rows"][k], cycle["first"]["rows"][k]
                check(all(a[f] == b[f] for f in ("token", "strike", "expiry", "lot")))
                check(a["traded"] < b["traded"] and a["volume"] < b["volume"])
        expected = replay(cycle["first"], cycle["last"], cash)
        check(json.dumps(expected, sort_keys=True) == json.dumps(cycle, sort_keys=True))
        positions = dict.fromkeys(LEGS, 0)
        for fill in cycle["fills"]:
            delta = fill["units"] if fill["side"] == "BUY" else -fill["units"]
            positions[fill["leg"]] += delta
            cash -= delta*fill["price"] + fill["fees"]
            check(cash >= 0 and min(positions.values()) >= 0)
        check(not any(positions.values()) and cash == cycle["closing"])
        last = cycle["last"]
    return dict(cash=cash, net=cash-initial, fills=len(cycles)*8, open_units=0,
                loss_stop=loss_stop(cash, initial, limit))
