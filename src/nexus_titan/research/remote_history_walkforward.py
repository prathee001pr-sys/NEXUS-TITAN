"""Prior-session selection on pinned, unverified legacy futures labels only."""
from decimal import Decimal, Context, localcontext
from fractions import Fraction
from hashlib import sha256

from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked, fetch_pinned_text
from nexus_titan.data.remote_history_monthly import _preflight, _group, EXPECTED_LABELS

# Fixed order breaks ties in favour of the existing baseline. All methods
# predict on the same origins; abstentions and flat targets earn no credit.
RULES = (("SMA_5_10", 5, 10), ("SMA_3_8", 3, 8), ("SMA_10_20", 10, 20),
         ("PERSISTENCE", 0, 0))
WARMUP_DAYS = 3
LOOKBACK_DAYS = 5


def _sign(value):
    return (value > 0) - (value < 0)


def _fingerprint(prices):
    # Exact scale-invariant path; a relabelled/scaled prior session is not
    # a fresh evaluation sample. No inference about contract identity.
    first = Fraction(prices[0])
    payload = ",".join(str(Fraction(p) / first) for p in prices)
    return sha256(payload.encode("ascii")).hexdigest()


def _score(prices):
    result = {name: dict(opportunities=0, calls=0, correct=0) for name, _, _ in RULES}
    with localcontext(Context(prec=40)):
        for origin in range(19, len(prices) - 1):
            actual = _sign(prices[origin + 1] - prices[origin])
            for name, fast, slow in RULES:
                prediction = (_sign(sum(prices[origin-fast+1:origin+1])*slow
                                    - sum(prices[origin-slow+1:origin+1])*fast)
                              if fast else _sign(prices[origin] - prices[origin-1]))
                counts = result[name]
                counts["opportunities"] += 1
                counts["calls"] += int(prediction != 0)
                counts["correct"] += int(prediction != 0 and prediction == actual)
    return result


def _empty():
    return dict(opportunities=0, calls=0, correct=0)


def _add(total, counts):
    for key in total:
        total[key] += counts[key]


def _rates(counts):
    n, calls = counts["opportunities"], counts["calls"]
    return dict(counts, correctness_per_opportunity=counts["correct"]/n if n else None,
                directional_hit_rate=counts["correct"]/calls if calls else None,
                coverage=calls/n if n else None)


def walkforward_month(partitions, *, month):
    if (type(partitions) is not tuple or len(partitions) != 2
            or any(type(p) is not tuple or len(p) != 2 for p in partitions)):
        raise RemoteHistoryBlocked("Two immutable pinned source pairs required")
    specs = tuple(p[0] for p in partitions)
    _preflight(specs, month)
    if tuple(s.symbol for s in specs) != ("NIFTY_F1", "BANKNIFTY_F1"):
        raise RemoteHistoryBlocked("Futures label pair required")
    audits, groups = zip(*(_group(s, raw, month, close_type=Decimal) for s, raw in partitions))
    seen = [set(), set()]
    history = []
    sessions = []
    totals = [{"selected": _empty(), "baseline": _empty(), "persistence": _empty()} for _ in specs]
    for day in sorted(set(groups[0]) | set(groups[1])):
        entry = {"date": day.isoformat()}
        rows = [group.get(day, []) for group in groups]
        if any(tuple(t for t, _ in series) != EXPECTED_LABELS for series in rows):
            sessions.append(dict(entry, status="EXCLUDED_INCOMPLETE_PROFILE"))
            continue
        prices = [[p for _, p in series] for series in rows]
        fingerprints = [_fingerprint(p) for p in prices]
        repeated = any(f in prior for f, prior in zip(fingerprints, seen))
        for f, prior in zip(fingerprints, seen):
            prior.add(f)
        if repeated:
            sessions.append(dict(entry, status="EXCLUDED_REPEATED_PRICE_PATH"))
            continue
        scores = [_score(p) for p in prices]
        window = history[-LOOKBACK_DAYS:]
        if len(window) < WARMUP_DAYS:
            sessions.append(dict(entry, status="WARMUP_ONLY"))
        else:
            evaluated = []
            for i, spec in enumerate(specs):
                # Each candidate has identical opportunities, so maximizing
                # correct count is equivalent to maximizing the common rate.
                training = {name: sum(past[i][name]["correct"] for _, past in window)
                            for name, _, _ in RULES}
                selected = max(training, key=training.get)
                matched = {"selected": scores[i][selected], "baseline": scores[i][RULES[0][0]],
                           "persistence": scores[i]["PERSISTENCE"]}
                for key, counts in matched.items():
                    _add(totals[i][key], counts)
                evaluated.append(dict(symbol=spec.symbol, selected_rule=selected,
                                      training_correct=training,
                                      **{k: _rates(v) for k, v in matched.items()}))
            sessions.append(dict(entry, status="PRIOR_SESSION_EVALUATION",
                                 training_dates=[d for d, _ in window], series=evaluated))
        history.append((entry["date"], scores))
    evaluated_days = sum(s["status"] == "PRIOR_SESSION_EVALUATION" for s in sessions)
    return {
        "schema": "titan.remote-history.walkforward.v1",
        "status": "RETROSPECTIVE_UNVERIFIED_LABEL_RESEARCH_ONLY" if evaluated_days else "INSUFFICIENT_PRIOR_SESSIONS",
        "month": month.isoformat(), "source_sha256": [a["sha256"] for a in audits],
        "source_rows": sum(a["source_rows"] for a in audits),
        "candidate_rules": [name for name, _, _ in RULES], "warmup_days": WARMUP_DAYS,
        "lookback_days": LOOKBACK_DAYS, "first_origin_index": 19, "target_horizon_labels": 1,
        "evaluated_days": evaluated_days, "sessions": sessions,
        "series": [dict(symbol=s.symbol, **{k: _rates(v) for k, v in t.items()}) for s, t in zip(specs, totals)],
        "independent_holdout_verified": False, "exchange_history_authenticated": False,
        "contract_identity_verified": False, "calendar_coverage_verified": False,
        "timestamp_semantics_verified": False, "license_verified": False,
        "execution_costs_verified": False, "real_fo_backtest_verified": False,
        "strategy_performance_verified": False, "strategy_promotion_authorized": False,
        "paper_order_authorized": False, "live_trading_authorized": False, "broker_orders_transmitted": 0,
    }


def fetch_and_walkforward_month(specs, *, month, allow_network=False):
    if allow_network is not True:
        raise RemoteHistoryBlocked("Explicit read-only network opt-in required")
    _preflight(specs, month)
    if tuple(s.symbol for s in specs) != ("NIFTY_F1", "BANKNIFTY_F1"):
        raise RemoteHistoryBlocked("Futures label pair required")
    return walkforward_month(tuple((s, fetch_pinned_text(s, allow_network=True)) for s in specs), month=month)
