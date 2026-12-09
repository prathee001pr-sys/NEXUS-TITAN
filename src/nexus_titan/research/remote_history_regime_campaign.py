"""Fixed regime/holding-period experiments on unverified futures labels."""
from datetime import date
from decimal import Decimal
from fractions import Fraction

from nexus_titan.data.remote_history_inspection import RemoteHistoryBlocked
from nexus_titan.data.remote_history_monthly import _group, EXPECTED_LABELS
from nexus_titan.research.remote_history_cost_campaign import _validate, _net, _report, UNIT
from nexus_titan.research.remote_history_walkforward import _fingerprint, _sign

# Every rule has the same decision origins, including CASH. A shorter hold
# leaves its slot unused rather than receiving additional opportunities.
RULES = (("CASH", 0), ("SMA_5_10_H30", 30),
         *((f"{regime}_H{h}", h) for regime in ("TREND", "RANGE") for h in (5, 15, 30)))
WARMUP = 5
LOOKBACK = 10


def _daily(prices):
    p = tuple(Fraction(x) for x in prices)
    scores = {name: [0, 0, 0] for name, _ in RULES}
    regimes = dict(TREND=0, RANGE=0, MIXED=0)
    for i in range(29, len(p)-31, 31):
        displacement = p[i]-p[i-20]
        path = sum(abs(p[j]-p[j-1]) for j in range(i-19, i+1))
        efficiency = abs(displacement)/path if path else Fraction(0)
        regime = "TREND" if efficiency >= Fraction(7, 20) else "RANGE" if efficiency <= Fraction(1, 5) else "MIXED"
        regimes[regime] += 1
        for name, hold in RULES:
            signal = 0
            if name == "SMA_5_10_H30":
                signal = _sign(2*sum(p[i-4:i+1])-sum(p[i-9:i+1]))
            elif name.startswith("TREND_") and regime == "TREND":
                signal = _sign(displacement)
            elif name.startswith("RANGE_") and regime == "RANGE":
                signal = _sign(sum(p[i-19:i+1])-20*p[i])
            row = scores[name]
            row[0] += 1
            if signal:
                row[1] += 1
                row[2] += round(signal*(p[i+1+hold]-p[i+1])/p[i+1]*10000*UNIT)
    return scores, regimes


def _choose(window, market):
    evidence = {}
    for name, _ in RULES:
        rows = [past[market][name] for _, past in window]
        net5 = sum(_net(r, 5) for r in rows)
        net10 = sum(_net(r, 10) for r in rows)
        positive = sum(_net(r, 5) > 0 for r in rows)
        trips = sum(r[1] for r in rows)
        eligible = name == "CASH" or (trips >= 10 and positive*2 > len(rows) and net5 > 0 and net10 >= 0)
        evidence[name] = dict(net5_microbps=net5, net10_microbps=net10,
                              positive_days=positive, trips=trips, eligible=eligible)
    chosen = max((n for n, _ in RULES if evidence[n]["eligible"]),
                 key=lambda n: evidence[n]["net5_microbps"])
    return chosen, evidence


def run_regime_campaign(months, *, holdout_from=None):
    """Prior-only selection, or freeze choices before a declared month boundary.

    The frozen mode is a chronological protocol on unverified labels, not
    evidence of independent or previously unseen market data.
    """
    _validate(months)
    frozen_mode = holdout_from is not None
    if frozen_mode:
        dates = [m for m, _ in months]
        if (type(holdout_from) is not date or holdout_from not in dates[1:] or
                any(b.year*12+b.month-a.year*12-a.month != 1
                    for a, b in zip(dates, dates[1:]))):
            raise RemoteHistoryBlocked("Frozen holdout requires a later declared month and contiguous pairs")
    frozen_window = None
    frozen_choices = None
    seen = [set(), set()]
    history, sessions, pins = [], [], []
    totals = [{n: [0, 0, 0] for n in ("selected", "baseline", "cash")} for _ in range(2)]
    last = None
    for month, partitions in months:
        if last and month.year*12+month.month-last.year*12-last.month != 1:
            history.clear()
        last = month
        in_holdout = frozen_mode and month >= holdout_from
        if in_holdout and frozen_window is None:
            frozen_window = tuple(history[-LOOKBACK:])
            if len(frozen_window) >= WARMUP:
                frozen_choices = tuple(_choose(frozen_window, i) for i in range(2))
        audits, groups = zip(*(_group(s, raw, month, close_type=Decimal) for s, raw in partitions))
        pins.extend(dict(symbol=s.symbol, month=month.isoformat(), sha256=a["sha256"], rows=a["source_rows"])
                    for (s, _), a in zip(partitions, audits))
        for day in sorted(set(groups[0]) | set(groups[1])):
            entry = dict(date=day.isoformat())
            rows = [g.get(day, []) for g in groups]
            if any(tuple(t for t, _ in r) != EXPECTED_LABELS for r in rows):
                sessions.append(dict(entry, status="EXCLUDED_INCOMPLETE_PROFILE"))
                continue
            prices = [[v for _, v in r] for r in rows]
            fps = [_fingerprint(p) for p in prices]
            repeat = any(f in prior for f, prior in zip(fps, seen))
            for f, prior in zip(fps, seen):
                prior.add(f)
            if repeat:
                sessions.append(dict(entry, status="EXCLUDED_REPEATED_PRICE_PATH"))
                continue
            scores, regimes = zip(*(_daily(p) for p in prices))
            window = frozen_window if in_holdout else history[-LOOKBACK:]
            if frozen_mode and not in_holdout:
                sessions.append(dict(entry, status="CALIBRATION_ONLY"))
            elif len(window) < WARMUP:
                sessions.append(dict(entry, status="INSUFFICIENT_FROZEN_CALIBRATION" if in_holdout else "WARMUP_ONLY"))
            else:
                series = []
                for i, (spec, _) in enumerate(partitions):
                    chosen, evidence = frozen_choices[i] if in_holdout else _choose(window, i)
                    matched = dict(selected=scores[i][chosen], baseline=scores[i]["SMA_5_10_H30"], cash=scores[i]["CASH"])
                    for name, r in matched.items():
                        totals[i][name] = [x+y for x, y in zip(totals[i][name], r)]
                    series.append(dict(symbol=spec.symbol, selected_rule=chosen, training=evidence,
                                       regime_slots=regimes[i], **{k: _report(v) for k, v in matched.items()}))
                sessions.append(dict(entry, status="EVALUATED", training_dates=[d for d, _ in window], series=series))
            if not in_holdout:
                history.append((entry["date"], scores))
    n = sum(s["status"] == "EVALUATED" for s in sessions)
    report = dict(schema="titan.remote-history.regime-campaign.v1", evaluated_days=n,
                status="UNVERIFIED_LABEL_REGIME_RESEARCH_ONLY" if n else "INSUFFICIENT_PRIOR_SESSIONS",
                rules=[name for name, _ in RULES], warmup_days=WARMUP, lookback_days=LOOKBACK,
                selection_cost_bps=5, stress_cost_bps=10, source_pins=pins, sessions=sessions,
                series=[dict(symbol=s, **{k: _report(v) for k, v in t.items()})
                        for s, t in zip(("NIFTY_F1", "BANKNIFTY_F1"), totals)],
                independent_holdout_verified=False, exchange_history_authenticated=False,
                license_verified=False, execution_costs_verified=False, real_fo_backtest_verified=False,
                strategy_promotion_authorized=False, paper_order_authorized=False,
                live_trading_authorized=False, broker_orders_transmitted=0)

    if frozen_mode:
        report.update(schema="titan.remote-history.frozen-regime-campaign.v1",
                      status="UNVERIFIED_LABEL_FROZEN_HOLDOUT_ONLY" if n else "INSUFFICIENT_FROZEN_HOLDOUT",
                      holdout_from=holdout_from.isoformat(),
                      frozen_training_dates=[d for d, _ in frozen_window],
                      frozen_rules=[choice[0] for choice in frozen_choices] if frozen_choices else [],
                      calibration_days=sum(x["status"] == "CALIBRATION_ONLY" for x in sessions),
                      selection_frozen=True)
    return report
