"""Pure intraday spot proxies. Position changes are executed at subsequent opens."""

from .data import matrix
from .learning import bootstrap, holm, once

COSTS = (0, 1, 2, 5, 10)


def rules(m):
    import numpy as np
    import pandas as pd

    c = pd.DataFrame(m["close"].T)

    def ema(x, n):
        return x.ewm(span=n, adjust=False, min_periods=n).mean()

    def sma(x, n):
        return x.rolling(n).mean()

    def cross(a, b):
        d = a - b
        return ((d > 0) & (d.shift() <= 0)).astype(float) - (
            (d < 0) & (d.shift() >= 0)
        ).astype(float)

    def toggles(buy, sell):
        return buy.astype(float) - sell.astype(float)

    delta = c.diff()
    u = sma(delta.clip(lower=0), 14)
    v = sma((-delta).clip(lower=0), 14)
    rsi = 100 * u / (u + v).replace(0, np.nan)
    e1, e2 = ema(c, 12), ema(c, 26)
    s10, s20, s30 = sma(c, 10), sma(c, 20), sma(c, 30)
    h, l = pd.DataFrame(m["high"].T), pd.DataFrame(m["low"].T)
    tr = pd.DataFrame(
        np.maximum.reduce(
            [(h - l).values, abs(h - c.shift()).values, abs(l - c.shift()).values]
        )
    )
    atr = sma(tr, 14)
    band = s20 + 2 * c.rolling(20).std(ddof=0)
    trend = abs(s10 - s30) > atr
    momentum = cross(e1, e2)
    reversion = toggles(
        (rsi.shift() <= 30) & (rsi > 30), (rsi.shift() < 70) & (rsi >= 70)
    )
    signals = dict(
        ema=momentum,
        sma=cross(s10, s30),
        rsi=reversion,
        rsi_momentum=cross(rsi, 50),
        macd=cross(e1 - e2, ema(e1 - e2, 9)),
        atr_channel=toggles(c > e2 + 1.2 * atr, c < e2),
        bollinger=toggles((c > band) & (c.shift() <= band.shift()), c < s20),
        regime_adaptive=momentum.where(trend, reversion),
    )
    for name, x in signals.items():
        # At open i the last observable signal is from candle i-1.
        state = (
            x.replace(0, np.nan)
            .ffill()
            .shift(1)
            .fillna(0)
            .clip(lower=0)
            .values.T.astype("int8")
        )
        state[:, -1] = 0
        yield name, state


def record(m, symbol, name, i, a, b, side):
    import pandas as pd

    if (a < 1).any() or (b <= a).any() or (b >= 375).any():
        raise ValueError("invalid trade bounds")
    entry = m["open"][i, a]
    exit = m["open"][i, b]
    day = m["day"][i]
    return pd.DataFrame(
        dict(
            symbol=symbol,
            strategy=name,
            day=day,
            start=a,
            end=b,
            side=side,
            entry=entry,
            exit=exit,
            gross=side * (exit / entry - 1) * 10000,
        )
    )


def slow(m):
    # No annual fitting. Cap each low-turnover rule at two chronological entries.
    import numpy as np

    c = m["close"]
    hi = m["high"][:, :30].max(1)
    lo = m["low"][:, :30].min(1)
    for hold in (15, 30, 60):
        starts = np.arange(max(60, hold + 1), 375 - hold, hold)
        if (starts - hold - 1 < 0).any():
            raise ValueError("negative previous index")
        x = c[:, starts - 1]
        move = (x / c[:, starts - hold - 1] - 1) * 10000
        orb = (x > hi[:, None]).astype(int) - (x < lo[:, None]).astype(int)
        for name, sig in [
            ("breakout", orb),
            ("momentum", np.sign(move) * (abs(move) > 15)),
            ("reversion", -np.sign(move) * (abs(move) > 15)),
        ]:
            i, j = np.where((sig != 0) & ((sig != 0).cumsum(axis=1) <= 2))
            yield name + str(hold), i, starts[j], starts[j] + hold, sig[i, j]


def backtest(d, symbol):
    import numpy as np
    import pandas as pd

    m = matrix(d)
    rows = []
    for name, state in rules(m):
        i, a = np.where(np.diff(state, prepend=0, axis=1) > 0)
        j, b = np.where(np.diff(state, prepend=0, axis=1) < 0)
        if not np.array_equal(i, j):
            raise ValueError("overnight state")
        rows.append(record(m, symbol, name, i, a, b, 1))
    for args in slow(m):
        rows.append(record(m, symbol, *args))
    return pd.concat(rows, ignore_index=True)


def ml_trades(f):
    import pandas as pd

    rows = []
    for k in (
        "price_only",
        "multi",
        "price",
        "cross",
        "volatility",
        "equal",
        "weighted",
        "adaptive",
        "stacked",
        "nested",
        "conditioned",
        "confidence",
    ):
        pred = f[k + "_ret"] if k in ("price_only", "multi") else f.forecast_bps
        valid = (f[k] >= 0.55) & (pred > 15)
        if k not in ("price_only", "multi"):
            valid &= f.dispersion < 0.08
        sub = f.loc[once(f, valid)]
        rows.append(
            pd.DataFrame(
                dict(
                    symbol=sub.symbol,
                    strategy="ml_" + k,
                    day=sub.day,
                    start=sub.slot,
                    end=sub.slot + 60,
                    side=1,
                    entry=sub.entry,
                    exit=sub.exit,
                    gross=sub.future,
                )
            )
        )
    return pd.concat(rows, ignore_index=True)


def risk_filter(t, limit=150):
    # Stop initiating new positions after realized net losses exceed the daily limit.
    t = t.sort_values(["strategy", "day", "start"]).copy()
    group = ["symbol", "strategy", "day"]
    if (t.start < t.groupby(group).end.shift()).any():
        raise ValueError("overlapping trade")
    t["net5"] = t.gross - 10
    prior = t.groupby(group).net5.cumsum() - t.net5
    t["veto"] = prior.groupby([t[k] for k in group]).cummin() <= -limit
    return t


def summary(x, days, cost):
    import numpy as np

    n = len(x)
    r = x.gross - cost * 2
    g = float(x.gross.sum())
    daily = r.groupby(x.day).sum().reindex(days, fill_value=0)
    eq = daily.cumsum()
    dd = eq - eq.cummax().clip(lower=0)
    loss = -r[r < 0].sum()
    downside = np.sqrt(np.minimum(daily, 0).pow(2).mean())
    return dict(
        sessions=len(days),
        trades=n,
        bps_side=cost,
        gross_bps=g,
        net_bps=float(r.sum()),
        expectancy=r.mean(),
        profit_factor=r[r > 0].sum() / loss if loss > 0 else None,
        drawdown_bps=-dd.min(),
        sharpe=np.sqrt(252) * daily.mean() / daily.std() if daily.std() > 0 else None,
        sortino=np.sqrt(252) * daily.mean() / downside if downside > 0 else None,
        win_rate=(r > 0).mean(),
        turnover_sides=2 * n,
        exposure=(x.end - x.start).sum() / (375 * len(days)),
        trades_per_day=n / len(days),
        break_even_per_side=g / (2 * n) if n else None,
    ), daily


def assess(trades, dates, aligned, symbol):
    import pandas as pd

    metrics = []
    curves = []
    tests = []
    gates = []
    folds = []
    names = sorted(
        set(trades.strategy)
        | {"CASH"}
        | {
            "ml_" + x
            for x in (
                "price_only",
                "multi",
                "price",
                "cross",
                "volatility",
                "equal",
                "weighted",
                "adaptive",
                "stacked",
                "nested",
                "conditioned",
                "confidence",
            )
        }
    )
    for name in names:
        m = name.startswith("ml_")
        days = aligned[aligned.year >= 2018] if m else dates
        x = trades[(trades.strategy == name) & ~trades.veto]
        if not x.day.isin(days).all():
            raise ValueError("unaligned dates")
        periods = {
            "development": days[days.year <= 2023],
            "retrospective": days[days.year >= 2024],
            "without2020": days[(days.year != 2020) & (days.year <= 2023)],
            "validation": days[(days.year >= 2021) & (days.year <= 2023)],
        }
        if not m:
            periods["train"] = days[days.year <= 2020]
        periods.update({str(y): days[days.year == y] for y in days.year.unique()})
        for period, grid in periods.items():
            if not len(grid):
                continue
            subset = x[x.day.isin(grid)]
            desc = dict(symbol=symbol, strategy=name, period=period)
            # Calculate daily returns once for annual partitions and all cost stresses for named windows.
            for cost in (5,) if period.isdigit() else COSTS:
                score, daily = summary(subset, grid, cost)
                metrics.append({**desc, **score})
                if cost == 5 and period in ("development", "retrospective"):
                    eq = daily.cumsum()
                    curves.append(
                        pd.DataFrame(
                            {
                                **desc,
                                "day": grid,
                                "daily_bps": daily.values,
                                "equity_bps": eq.values,
                                "drawdown_bps": (eq - eq.cummax().clip(lower=0)).values,
                            }
                        )
                    )
                    if name != "CASH" and len(grid) >= 20:
                        tests.append(dict(**desc, **bootstrap(daily)))
    metrics = pd.DataFrame(metrics)
    tests = holm(pd.DataFrame(tests))
    base = metrics[metrics.bps_side == 5]
    for name in names:
        if name == "CASH":
            continue
        table = base[base.strategy == name].set_index("period")
        if "development" not in table.index:
            continue
        d = table.loc["development"]
        reasons = []
        if d.trades < 100:
            reasons.append("LOW_COUNT")
        if d.net_bps <= 0:
            reasons.append("NONPOSITIVE")
        if table.loc["without2020", "net_bps"] <= 0:
            reasons.append("FAIL_EX_2020")
        if (
            "retrospective" not in table.index
            or table.loc["retrospective", "net_bps"] <= 0
        ):
            reasons.append("NO_LATER_SUPPORT")
        if d.gross_bps <= 20 * d.trades:
            reasons.append("FAIL_10BPS_STRESS")
        t = tests[(tests.strategy == name) & (tests.period == "development")]
        if t.empty or t.iloc[0].p_holm >= 0.05 or t.iloc[0].lo <= 0:
            reasons.append("NO_ADJUSTED_SUPPORT")
        gates.append(
            dict(
                symbol=symbol,
                strategy=name,
                status="REJECT" if reasons else "REVIEW_ONLY",
                reasons="|".join(reasons + ["RETROSPECTIVE_PROXY"]),
                promotion=False,
            )
        )
    fixed = base[~base.strategy.str.startswith("ml_")]
    for year in range(2018, 2027):
        prev = (
            fixed[fixed.period.isin([str(year - i) for i in (1, 2, 3)])]
            .groupby("strategy")
            .agg({"net_bps": "sum", "trades": "sum", "period": "size"})
        )
        eligible = prev[
            (prev.period == 3)
            & (prev.trades >= 100)
            & (prev.net_bps > prev.trades * 10)
        ]
        choice = eligible.net_bps.idxmax() if len(eligible) else "CASH"
        target = fixed[(fixed.strategy == choice) & (fixed.period == str(year))]
        if len(target):
            folds.append(
                dict(
                    symbol=symbol,
                    year=year,
                    train_through=year - 1,
                    choice=choice,
                    net5=target.net_bps.iloc[0],
                )
            )
    return metrics, pd.concat(curves), tests, pd.DataFrame(gates), pd.DataFrame(folds)
