"""Bounded delayed-entry, cost-sensitivity research on pinned futures labels."""
from datetime import date
from decimal import Decimal
from fractions import Fraction

from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked
from nexus_titan.data.remote_history_monthly import _preflight, _group, EXPECTED_LABELS
from nexus_titan.research.remote_history_walkforward import RULES, _fingerprint, _sign

COSTS = (0, 2, 5, 10)
UNIT = 1_000_000  # integer micro-basis-points
CANDIDATES = (("CASH", 0, 0), *RULES)


def _daily(prices):
    # Exact rational arithmetic; quantize each hypothetical return once.
    p = [Fraction(x) for x in prices]
    prefix = [Fraction(0)]
    for x in p:
        prefix.append(prefix[-1] + x)
    out = {name: [0, 0, 0] for name, _, _ in CANDIDATES}
    for i in range(19, len(p) - 2, 2):
        change = (p[i+2] - p[i+1]) / p[i+1]
        for name, fast, slow in CANDIDATES:
            signal = (0 if name == "CASH" else
                      _sign((prefix[i+1]-prefix[i+1-fast])*slow -
                            (prefix[i+1]-prefix[i+1-slow])*fast) if fast else
                      _sign(p[i]-p[i-1]))
            row = out[name]
            row[0] += 1
            row[1] += int(signal != 0)
            row[2] += round(signal * change * 10000 * UNIT)
    return out


def _net(row, cost):
    return row[2] - row[1] * cost * UNIT


def _report(row):
    return dict(opportunities=row[0], hypothetical_round_trips=row[1],
                gross_sum_microbps=row[2],
                net_sum_microbps={str(c): _net(row, c) for c in COSTS},
                net_mean_bps_per_opportunity={str(c): _net(row, c)/UNIT/row[0] if row[0] else None for c in COSTS})


def _validate(months):
    if type(months) is not tuple or not 1 <= len(months) <= 5:
        raise RemoteHistoryBlocked("One to five ordered month pairs required")
    last = None
    identities = set()
    source = None
    size = 0
    for item in months:
        if type(item) is not tuple or len(item) != 2:
            raise RemoteHistoryBlocked("Invalid campaign month pair")
        month, partitions = item
        if (type(partitions) is not tuple or len(partitions) != 2 or
                any(type(p) is not tuple or len(p) != 2 for p in partitions)):
            raise RemoteHistoryBlocked("Two pinned source pairs required")
        specs = tuple(p[0] for p in partitions)
        _preflight(specs, month)
        if tuple(s.symbol for s in specs) != ("NIFTY_F1", "BANKNIFTY_F1"):
            raise RemoteHistoryBlocked("Futures label pair required")
        if last is not None and month <= last:
            raise RemoteHistoryBlocked("Months must be strictly increasing")
        last = month
        for spec in specs:
            key = (spec.repository.lower(), spec.revision)
            if source is None:
                source = key
            if key != source or spec.blob_sha1 in identities:
                raise RemoteHistoryBlocked("Mixed source revision or repeated blob")
            identities.add(spec.blob_sha1)
            size += spec.byte_count
    if size > 16*1024*1024:
        raise RemoteHistoryBlocked("Campaign payload exceeds budget")


def run_cost_campaign(months):
    """Select on prior net score at fixed 5 bps, then score all cost scenarios."""
    _validate(months)
    seen = [set(), set()]
    history, sessions, pins = [], [], []
    totals = [{k: [0, 0, 0] for k in ("selected", "baseline", "cash")} for _ in range(2)]
    last_month = None
    for month, partitions in months:
        if last_month and (month.year*12+month.month)-(last_month.year*12+last_month.month) != 1:
            history.clear()  # do not silently bridge unobserved months
        last_month = month
        audits, groups = zip(*(_group(s, raw, month, close_type=Decimal) for s, raw in partitions))
        pins.extend(dict(month=month.isoformat(), symbol=s.symbol, sha256=a["sha256"], rows=a["source_rows"])
                    for (s, _), a in zip(partitions, audits))
        for day in sorted(set(groups[0]) | set(groups[1])):
            entry = {"date": day.isoformat()}
            rows = [g.get(day, []) for g in groups]
            if any(tuple(t for t, _ in r) != EXPECTED_LABELS for r in rows):
                sessions.append(dict(entry, status="EXCLUDED_INCOMPLETE_PROFILE"))
                continue
            prices = [[p for _, p in r] for r in rows]
            fingerprints = [_fingerprint(p) for p in prices]
            repeated = any(f in prior for f, prior in zip(fingerprints, seen))
            for f, prior in zip(fingerprints, seen):
                prior.add(f)
            if repeated:
                sessions.append(dict(entry, status="EXCLUDED_REPEATED_PRICE_PATH"))
                continue
            scores = [_daily(p) for p in prices]
            window = history[-5:]
            if len(window) < 3:
                sessions.append(dict(entry, status="WARMUP_ONLY"))
            else:
                series = []
                for i, (spec, _) in enumerate(partitions):
                    training = {name: sum(_net(past[i][name], 5) for _, past in window)
                                for name, _, _ in CANDIDATES}
                    chosen = max(training, key=training.get)
                    matched = {"selected": scores[i][chosen], "baseline": scores[i]["SMA_5_10"],
                               "cash": scores[i]["CASH"]}
                    for k, row in matched.items():
                        totals[i][k] = [a+b for a,b in zip(totals[i][k], row)]
                    series.append(dict(symbol=spec.symbol, selected_rule=chosen,
                                       training_net_microbps=training,
                                       **{k: _report(v) for k,v in matched.items()}))
                sessions.append(dict(entry, status="EVALUATED", training_dates=[d for d,_ in window], series=series))
            history.append((entry["date"], scores))
    n = sum(s["status"] == "EVALUATED" for s in sessions)
    return dict(schema="titan.remote-history.cost-campaign.v1", evaluated_days=n,
                status="UNVERIFIED_LABEL_COST_SENSITIVITY_ONLY" if n else "INSUFFICIENT_PRIOR_SESSIONS",
                selection_cost_bps=5, round_trip_cost_bps=list(COSTS), source_pins=pins,
                sessions=sessions, series=[dict(symbol=s, **{k:_report(v) for k,v in t.items()})
                    for s,t in zip(("NIFTY_F1", "BANKNIFTY_F1"), totals)],
                exchange_history_authenticated=False, license_verified=False,
                execution_costs_verified=False, independent_holdout_verified=False,
                real_fo_backtest_verified=False, strategy_promotion_authorized=False,
                paper_order_authorized=False, live_trading_authorized=False, broker_orders_transmitted=0)
