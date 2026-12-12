"""Causal feature extraction, historical replication and nested model comparison."""

from .data import matrix

ROLES = {
    "price": ["slot", "r15", "r30", "r60", "vol30"],
    "cross": ["slot", "peer15", "peer30", "peer60"],
    "volatility": ["slot", "vix15", "vix30", "vix_level"],
}
OWN = ROLES["price"] + ["range30"]
MULTI = OWN + ["peer30", "peer60", "vix30", "vix_level"]
EXT = MULTI + [
    "gap_open",
    "first30",
    "r5",
    "range60",
    "relative",
    "efficiency",
    "vol60",
]
SLOTS = (61, 121, 181, 241, 301)


def features(frames, symbol):
    import numpy as np
    import pandas as pd

    peer = "BANKNIFTY" if symbol == "NIFTY" else "NIFTY"
    m, p, v = [matrix(frames[k]) for k in (symbol, peer, "VIX")]
    days = m["day"]
    if not days.equals(p["day"]) or not days.equals(v["day"]):
        raise ValueError("market time mismatch")
    o, c = m["open"], m["close"]
    rows = []
    for t in SLOTS:
        if t < 61 or t + 60 >= 375:
            raise ValueError("unsafe feature horizon")

        def r(a, h):
            if t - 1 - h < 0:
                raise ValueError("negative index")
            return (a[:, t - 1] / a[:, t - h - 1] - 1) * 10000

        def span(h):
            return (
                m["high"][:, t - h : t].max(1) / m["low"][:, t - h : t].min(1) - 1
            ) * 10000

        def vol(h):
            return np.diff(np.log(c[:, t - h - 1 : t]), axis=1).std(1) * 10000

        future = (o[:, t + 60] / o[:, t] - 1) * 10000
        path = np.abs(np.diff(c[:, t - 31 : t], axis=1)).sum(1)
        at = days + pd.Timedelta(minutes=555 + t)
        rows.append(
            pd.DataFrame(
                dict(
                    symbol=symbol,
                    day=days,
                    year=days.year,
                    slot=t,
                    at=at,
                    resolved=at + pd.Timedelta(minutes=60),
                    entry=o[:, t],
                    exit=o[:, t + 60],
                    future=future,
                    label=(future > 10).astype(int),
                    r5=r(c, 5),
                    r15=r(c, 15),
                    r30=r(c, 30),
                    r60=r(c, 60),
                    vol30=vol(30),
                    vol60=vol(60),
                    range30=span(30),
                    range60=span(60),
                    peer15=r(p["close"], 15),
                    peer30=r(p["close"], 30),
                    peer60=r(p["close"], 60),
                    vix15=r(v["close"], 15),
                    vix30=r(v["close"], 30),
                    vix_level=v["close"][:, t - 1],
                    gap_open=(c[:, t - 1] / o[:, 0] - 1) * 10000,
                    first30=(c[:, 29] / o[:, 0] - 1) * 10000,
                    relative=r(c, 30) - r(p["close"], 30),
                    efficiency=np.abs(c[:, t - 1] - c[:, t - 31])
                    / np.maximum(path, 1e-10),
                )
            )
        )
    f = pd.concat(rows, ignore_index=True).sort_values("at").reset_index(drop=True)
    f["regime"] = np.select(
        [f.vix_level >= 25, f.efficiency >= 0.35],
        ["HIGH_VIX", "TREND"],
        default="OTHER",
    )
    return f


def logistic():
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))


def annual(f, year):
    from sklearn.linear_model import Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    train = f[(f.year >= year - 3) & (f.year < year)]
    test = f[f.year == year].copy()
    if len(train) < 100 or test.empty or train.resolved.max() >= test["at"].min():
        raise ValueError("invalid annual split")
    test["train_end"] = train.resolved.max()
    test["base"] = train.label.mean()
    for key, cols in {**ROLES, "price_only": OWN, "multi": MULTI}.items():
        test[key] = (
            logistic().fit(train[cols], train.label).predict_proba(test[cols])[:, 1]
        )
        if key in ["price_only", "multi"]:
            test[key + "_ret"] = (
                make_pipeline(StandardScaler(), Ridge(alpha=100))
                .fit(train[cols], train.future)
                .predict(test[cols])
            )
    return test


def once(d, condition):
    return condition & (condition.groupby(d.day).cumsum() == 1)


def consensus(f):
    import numpy as np

    f = f.sort_values("at").copy()
    if f["at"].duplicated().any() or (f["at"] < f.resolved.shift()).any():
        raise ValueError("overlap")
    cols = list(ROLES)
    p = f[cols].to_numpy()
    f["equal"] = p.mean(1)
    f["dispersion"] = p.std(1)
    strength = 0.05 + abs(p - f.base.to_numpy()[:, None])
    f["confidence"] = (p * strength).sum(1) / strength.sum(1)
    loss = (f[cols].sub(f.label, axis=0)) ** 2
    for year in f.year.unique():
        test = f.year == year
        past = (f.year < year) & (f.year >= year - 2)

        def weights(mask):
            if mask.sum() < 30:
                return np.full(3, 1 / 3)
            a = 1 / (0.05 + loss[mask].mean().values)
            return a / a.sum()

        w = weights(past)
        reg = 0.5 / 3 + 0.5 * w
        f.loc[test, "weighted"] = p[test] @ w
        f.loc[test, "adaptive"] = p[test] @ reg
        for i, name in enumerate(cols):
            f.loc[test, "weight_" + name] = reg[i]
        for r in f.regime[test].unique():
            ix = test & (f.regime == r)
            f.loc[ix, "conditioned"] = p[ix] @ (
                0.5 / 3 + 0.5 * weights(past & (f.regime == r))
            )
        f.loc[test, "stacked"] = (
            logistic()
            .fit(f.loc[past, cols], f.label[past])
            .predict_proba(f.loc[test, cols])[:, 1]
            if past.sum() >= 500 and f.label[past].nunique() == 2
            else f.equal[test]
        )
    for name in cols:
        f["without_" + name] = f[[k for k in cols if k != name]].mean(axis=1)
    return f


def splits(f, year):
    """Outer retrospective fold. Inner expanding windows stop one session before validation."""
    train = f[(f.year >= year - 3) & (f.year < year)]
    days = train.day.unique()
    if len(days) < 300:
        raise ValueError("need at least 300 sessions")

    def part(i, j):
        a = train[train.day < days[i - 1]]
        b = train[train.day.isin(days[i:j])]
        if b.empty or a.resolved.max() >= b["at"].min():
            raise ValueError("fold boundary")
        return a, b

    n = len(days)
    folds = [part(int(n * x), int(n * y) - 1) for x, y in ((0.50, 0.65), (0.65, 0.80))]
    a, b = part(int(n * 0.80), n - 1)
    return folds, a, b


def advanced(f, year):
    import numpy as np
    import pandas as pd
    from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
    from sklearn.linear_model import LogisticRegression, Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    test = annual(f, year)
    folds, a, b = splits(f, year)
    if b.resolved.max() >= test["at"].min():
        raise ValueError("calibration overlap")
    models = {
        "logit": logistic,
        "forest": lambda: RandomForestClassifier(
            n_estimators=80, max_depth=5, min_samples_leaf=60, n_jobs=1, random_state=42
        ),
        "boost": lambda: HistGradientBoostingClassifier(
            max_iter=60,
            max_leaf_nodes=7,
            min_samples_leaf=80,
            l2_regularization=5,
            learning_rate=0.05,
            early_stopping=False,
            random_state=42,
        ),
    }
    risks = {}
    rows = []
    for name, build in models.items():
        risks[name] = []
        for i, (x, y) in enumerate(folds):
            prob = build().fit(x[EXT], x.label).predict_proba(y[EXT])[:, 1]
            risks[name].append(float(np.mean((prob - y.label) ** 2)))
            rows.append(
                dict(
                    model=name,
                    fold=i,
                    train_end=x.resolved.max(),
                    validation_start=y["at"].min(),
                    validation_end=y.resolved.max(),
                    brier=risks[name][-1],
                )
            )
        mod = build().fit(a[EXT], a.label)
        q = mod.predict_proba(b[EXT])[:, 1]
        prob = mod.predict_proba(test[EXT])[:, 1]
        test[name + "_raw"] = prob

        def logit(p):
            p = np.clip(p, 1e-6, 1 - 1e-6)
            return np.log(p / (1 - p)).reshape(-1, 1)

        cal = LogisticRegression(max_iter=1000).fit(logit(q), b.label)
        test[name] = cal.predict_proba(logit(prob))[:, 1]
    selected = min(risks, key=lambda k: np.mean(risks[k]))
    test["selected"] = selected
    test["nested"] = test[selected]
    test["calibration_start"] = b["at"].min()
    test["calibration_end"] = b.resolved.max()
    test["advanced_train_end"] = a.resolved.max()
    reg = make_pipeline(StandardScaler(), Ridge(alpha=100)).fit(a[EXT], a.future)
    width = np.quantile(np.abs(b.future - reg.predict(b[EXT])), 0.9, method="higher")
    test["forecast_bps"] = reg.predict(test[EXT])
    test["lo90"] = test.forecast_bps - width
    test["hi90"] = test.forecast_bps + width
    drift = (test[EXT].mean() - a[EXT].mean()) / a[EXT].std().replace(0, np.nan)
    for item in rows:
        item.update(year=year, symbol=test.symbol.iloc[0], selected=selected)
    return (
        test,
        pd.DataFrame(rows),
        pd.DataFrame(
            dict(
                year=year,
                symbol=test.symbol.iloc[0],
                feature=EXT,
                standardized_shift=drift.values,
                alert=abs(drift.values) > 0.5,
            )
        ),
    )


MODELS = [
    "base",
    *ROLES,
    "equal",
    "weighted",
    "confidence",
    "conditioned",
    "adaptive",
    "stacked",
    "price_only",
    "multi",
    "logit_raw",
    "forest_raw",
    "boost_raw",
    "logit",
    "forest",
    "boost",
    "nested",
    *["without_" + k for k in ROLES],
]


def scorecards(f):
    import numpy as np
    import pandas as pd

    rows = []
    bins = []
    for label, part in [
        ("legacy", f[f.year.between(2019, 2023)]),
        ("historical", f[f.year <= 2023]),
        ("retrospective_2024plus", f[f.year >= 2024]),
        *f.groupby("year"),
        *f.groupby("regime"),
    ]:
        if not len(part):
            continue
        y = part.label.to_numpy()
        for k in MODELS:
            p = part[k].to_numpy()
            b = (p - y) ** 2
            pred = p >= 0.5
            bucket = np.minimum((p * 10).astype(int), 9)
            ece = 0.0
            for j in np.unique(bucket):
                mask = bucket == j
                err = abs(p[mask].mean() - y[mask].mean())
                ece += err * mask.mean()
                bins.append(
                    dict(
                        symbol=f.symbol.iloc[0],
                        period=str(label),
                        model=k,
                        bin=j,
                        samples=mask.sum(),
                        prob=p[mask].mean(),
                        observed=y[mask].mean(),
                    )
                )
            rows.append(
                dict(
                    symbol=f.symbol.iloc[0],
                    period=str(label),
                    model=k,
                    n=len(p),
                    brier=b.mean(),
                    accuracy=(pred == y).mean(),
                    ece=ece,
                    fp=(pred & (y == 0)).sum(),
                    fn=(~pred & (y == 1)).sum(),
                    gain_vs_base=((part.base - y) ** 2).mean() - b.mean(),
                    gain_vs_equal=((part.equal - y) ** 2).mean() - b.mean(),
                )
            )
    return pd.DataFrame(rows), pd.DataFrame(bins)


def bootstrap(values, B=2000, block=20, seed=42):
    """Paired moving-block bootstrap of per-day means. Centered one-sided test."""
    import numpy as np

    x = np.asarray(values, float)
    n = len(x)
    block = min(block, n)
    if n < 2 or not np.isfinite(x).all():
        raise ValueError("invalid sample")
    rng = np.random.default_rng(seed)
    k, r = divmod(n, block)
    cs = np.r_[0, np.cumsum(x)]
    starts = rng.integers(0, n - block + 1, (B, k))
    means = (cs[starts + block] - cs[starts]).sum(axis=1)
    if r:
        end = rng.integers(0, n - r + 1, B)
        means += cs[end + r] - cs[end]
    means /= n
    return dict(
        n_days=n,
        mean=x.mean(),
        lo=np.quantile(means, 0.025),
        hi=np.quantile(means, 0.975),
        p=(1 + int((means - x.mean() >= x.mean()).sum())) / (B + 1),
        block=block,
        repeats=B,
    )


def holm(d):
    import numpy as np

    order = np.argsort(d.p.values)
    out = np.zeros(len(d))
    out[order] = np.minimum(
        1, np.maximum.accumulate(d.p.values[order] * np.arange(len(d), 0, -1))
    )
    return d.assign(p_holm=out)


def compare(f):
    import pandas as pd

    rows = []
    for name, part in [
        ("legacy", f[f.year.between(2019, 2023)]),
        ("without2020", f[f.year.between(2019, 2023) & (f.year != 2020)]),
        ("2018_2023", f[f.year <= 2023]),
        ("retrospective_2024plus", f[f.year >= 2024]),
    ]:
        if not len(part):
            continue
        for k, ref in [
            ("equal", "base"),
            ("adaptive", "base"),
            *[
                (k, "equal")
                for k in (
                    "adaptive",
                    "conditioned",
                    "stacked",
                    "confidence",
                    "weighted",
                    "nested",
                )
            ],
        ]:
            x = (
                ((part[ref] - part.label) ** 2 - (part[k] - part.label) ** 2)
                .groupby(part.day)
                .mean()
            )
            rows.append(
                dict(
                    symbol=f.symbol.iloc[0],
                    period=name,
                    challenger=k,
                    benchmark=ref,
                    **bootstrap(x),
                )
            )
    return pd.DataFrame(rows)


def frozen(f):
    """Separate fixed refit at the retrospective boundary. No annual holdout feedback."""
    from sklearn.linear_model import Ridge
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    tr = f[f.year.between(2021, 2023)].copy()
    te = f[f.year >= 2024].copy()
    if te.empty or len(tr) < 100:
        raise ValueError("missing frozen split")
    tr = tr[tr.day < tr.day.max()]
    if tr.resolved.max() >= te["at"].min():
        raise ValueError("contaminated frozen period")
    te["train_end"] = tr.resolved.max()
    te["base"] = tr.label.mean()
    for key, cols in {**ROLES, "price_only": OWN, "multi": MULTI}.items():
        te[key] = logistic().fit(tr[cols], tr.label).predict_proba(te[cols])[:, 1]
        if key in ["price_only", "multi"]:
            te[key + "_ret"] = (
                make_pipeline(StandardScaler(), Ridge(alpha=100))
                .fit(tr[cols], tr.future)
                .predict(te[cols])
            )
            te[key + "_trade"] = once(te, (te[key] >= 0.55) & (te[key + "_ret"] > 15))
    te["equal"] = te[list(ROLES)].mean(axis=1)
    return te
