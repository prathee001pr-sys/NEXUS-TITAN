"""Regime-aware strategy evidence registry and recommendation-only selector.

This module recommends candidates for research review; it never routes orders.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


@dataclass(frozen=True)
class MarketRegime:
    name: str
    trend_percent: float
    volatility_percent: float
    lookback: int


@dataclass(frozen=True)
class StrategyRegimeEvidence:
    observation_id: str
    strategy_key: str
    regime: str
    observations: int
    net_return_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float | None
    source: str
    recorded_at: str


@dataclass(frozen=True)
class StrategyRecommendation:
    regime: str
    strategy_key: str | None
    score: float | None
    observations: int
    status: str
    explanation: str


class MarketRegimeDetector:
    """Transparent close-price detector; thresholds are explicit and configurable."""

    def __init__(self, lookback: int = 20, trend_threshold_pct: float = 2.0,
                 high_volatility_threshold_pct: float = 2.5) -> None:
        if isinstance(lookback, bool) or not isinstance(lookback, int) or lookback < 5:
            raise ValueError("lookback must be an integer of at least 5.")
        thresholds = (trend_threshold_pct, high_volatility_threshold_pct)
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in thresholds):
            raise ValueError("Regime thresholds must be finite positive numbers.")
        self.lookback = lookback
        self.trend_threshold_pct = trend_threshold_pct
        self.high_volatility_threshold_pct = high_volatility_threshold_pct

    def classify(self, candles: list[dict[str, float]]) -> MarketRegime:
        if len(candles) < self.lookback + 1:
            return MarketRegime("UNKNOWN", 0.0, 0.0, len(candles))
        raw = [c["close"] for c in candles[-(self.lookback + 1):]]
        if any(type(v) not in (int, float) or not 0 < v <= 1e15 for v in raw):
            raise ValueError("Regime detection requires bounded finite positive numeric close prices.")
        closes = [float(v) for v in raw]
        trend = (closes[-1] / closes[0] - 1.0) * 100.0
        returns = [(closes[i] / closes[i - 1] - 1.0) * 100.0 for i in range(1, len(closes))]
        if not math.isfinite(trend) or any(not math.isfinite(v) for v in returns):
            raise ValueError("Non-finite regime return calculation.")
        mean = sum(returns) / len(returns)
        if not math.isfinite(mean) or any(abs(v - mean) > 1e150 for v in returns):
            raise ValueError("Regime variance exceeds numeric bounds.")
        variance = sum((v - mean) ** 2 for v in returns) / len(returns)
        volatility = math.sqrt(variance)
        if not math.isfinite(volatility):
            raise ValueError("Non-finite regime volatility calculation.")
        if volatility >= self.high_volatility_threshold_pct:
            regime = "HIGH_VOLATILITY"
        elif trend >= self.trend_threshold_pct:
            regime = "TRENDING_UP"
        elif trend <= -self.trend_threshold_pct:
            regime = "TRENDING_DOWN"
        else:
            regime = "RANGING"
        return MarketRegime(regime, round(trend, 4), round(volatility, 4), self.lookback)


class StrategyEvidenceRegistry:
    def __init__(self, db_path: str | Path = "data/titan_learning.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS strategy_regime_evidence (
                observation_id TEXT PRIMARY KEY, strategy_key TEXT NOT NULL, regime TEXT NOT NULL,
                observations INTEGER NOT NULL, net_return_pct REAL NOT NULL,
                max_drawdown_pct REAL NOT NULL, sharpe_ratio REAL, source TEXT NOT NULL,
                recorded_at TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_strategy_regime ON strategy_regime_evidence(strategy_key, regime)")

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _observation(strategy_key: str, regime: str, observations: int, net_return_pct: float,
                     max_drawdown_pct: float, sharpe_ratio: float | None, source: str,
                     observation_id: str) -> StrategyRegimeEvidence:
        if any(type(v) is not str or not v.strip() or len(v) > 1000
               for v in (strategy_key, regime, source)):
            raise ValueError("strategy_key, regime and source are required.")
        if isinstance(observations, bool) or not isinstance(observations, int) or not 1 <= observations <= 10_000_000:
            raise ValueError("observations must be a positive integer.")
        values = [net_return_pct, max_drawdown_pct]
        if sharpe_ratio is not None:
            values.append(sharpe_ratio)
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not -1e12 <= v <= 1e12 or not math.isfinite(v) for v in values):
            raise ValueError("Performance values must be finite numbers.")
        if max_drawdown_pct < 0:
            raise ValueError("max_drawdown_pct cannot be negative.")
        return StrategyRegimeEvidence(observation_id, strategy_key.strip(), regime.strip().upper(),
            observations, float(net_return_pct), float(max_drawdown_pct),
            None if sharpe_ratio is None else float(sharpe_ratio), source.strip(), datetime.now(timezone.utc).isoformat())

    @staticmethod
    def _insert(db, item: StrategyRegimeEvidence) -> None:
        db.execute("INSERT INTO strategy_regime_evidence VALUES(?,?,?,?,?,?,?,?,?)", tuple(asdict(item).values()))

    def record(self, strategy_key: str, regime: str, observations: int, net_return_pct: float,
               max_drawdown_pct: float, sharpe_ratio: float | None, source: str) -> StrategyRegimeEvidence:
        item = self._observation(strategy_key, regime, observations, net_return_pct, max_drawdown_pct,
                                 sharpe_ratio, source, str(uuid.uuid4()))
        with self._connect() as db:
            self._insert(db, item)
        return item

    def record_cycle(self, regime: str, candles: Sequence[Mapping], leaderboard: Sequence[Mapping]) -> int:
        """Count each strategy on the same candle series once, even after restart."""
        fields = ("open", "high", "low", "close", "volume")
        # Timestamp relabeling alone must not turn repeated prices into new evidence.
        series = []
        for bar in candles:
            instrument = str(bar.get("symbol", "")).strip().upper()
            interval = str(bar.get("interval", "")).strip().lower()
            prices_and_volume = [float(bar[key]) if key in bar else None for key in fields]
            series.append([instrument, interval, *prices_and_volume])
        digest = hashlib.sha256(json.dumps(series, allow_nan=False, separators=(",", ":")).encode()).hexdigest()
        source = f"evolve-cohort:{digest}"
        items = []
        for row in leaderboard:
            if not isinstance(row, Mapping):
                raise ValueError("Strategy leaderboard rows must be mappings.")
            count = row.get("total_trades", 0)
            key = row.get("strategy", "")
            if type(count) is not int or not 0 <= count <= 10_000_000:
                raise ValueError("Strategy trade count must be a bounded non-negative integer.")
            if type(key) is not str or len(key) > 1000:
                raise ValueError("Strategy key must be bounded text.")
            key = key.strip()
            if count and not key:
                raise ValueError("Strategy key required for nonzero trade count.")
            if key and count >= 1:
                identity = f"{source}:{key}"
                items.append(self._observation(
                    key, regime, count, row.get("return_pct", 0.0),
                    row.get("max_drawdown_pct", 0.0), row.get("sharpe_ratio"), source, identity,
                ))
        added = 0
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in items:
                prior = db.execute("""SELECT observation_id, strategy_key, regime, observations,
                                    net_return_pct, max_drawdown_pct, sharpe_ratio, source
                                    FROM strategy_regime_evidence WHERE observation_id=?""",
                                   (item.observation_id,)).fetchone()
                if prior is None:
                    self._insert(db, item)
                    added += item.observations
                elif prior != tuple(asdict(item).values())[:-1]:
                    raise ValueError("Recorded strategy cohort contains different evidence")
        return added

    def recommend(self, regime: str, min_observations: int = 30,
                  max_drawdown_limit_pct: float = 10.0) -> StrategyRecommendation:
        if type(regime) is not str or not regime.strip() or len(regime) > 1000:
            raise ValueError("A bounded regime is required.")
        if isinstance(min_observations, bool) or not isinstance(min_observations, int) or min_observations < 30:
            raise ValueError("min_observations must be an integer of at least 30.")
        if isinstance(max_drawdown_limit_pct, bool) or not isinstance(max_drawdown_limit_pct, (int, float)) or not math.isfinite(max_drawdown_limit_pct) or max_drawdown_limit_pct < 0:
            raise ValueError("max_drawdown_limit_pct must be a finite non-negative number.")
        # Older automatic rows have no cohort identity and may contain repeated evidence.
        with self._connect() as db:
            rows = db.execute("""SELECT strategy_key, SUM(observations),
                SUM(net_return_pct * observations) / SUM(observations),
                MAX(max_drawdown_pct),
                SUM(COALESCE(sharpe_ratio, 0) * observations) / SUM(observations)
                FROM strategy_regime_evidence
                WHERE regime=? AND source NOT GLOB 'evolve-cycle:*' GROUP BY strategy_key
                HAVING SUM(CASE WHEN
                    typeof(observations) != 'integer' OR observations NOT BETWEEN 1 AND 10000000
                    OR typeof(net_return_pct) NOT IN ('integer','real')
                    OR net_return_pct NOT BETWEEN -1e12 AND 1e12
                    OR typeof(max_drawdown_pct) NOT IN ('integer','real')
                    OR max_drawdown_pct NOT BETWEEN 0 AND 1e12
                    OR (sharpe_ratio IS NOT NULL AND (typeof(sharpe_ratio) NOT IN ('integer','real')
                        OR sharpe_ratio NOT BETWEEN -1e12 AND 1e12))
                    THEN 1 ELSE 0 END) = 0""",
                (regime.strip().upper(),)).fetchall()
        eligible = []
        for key, count, avg_return, worst_dd, avg_sharpe in rows:
            if (type(count) is int and count >= min_observations
                    and all(type(v) in (float, int) and -1e12 <= v <= 1e12 and math.isfinite(v)
                            for v in (avg_return, worst_dd, avg_sharpe))
                    and 0 <= worst_dd <= max_drawdown_limit_pct):
                score = float(avg_return) + 0.25 * float(avg_sharpe) - 0.5 * float(worst_dd)
                eligible.append((score, key, count))
        if not eligible:
            return StrategyRecommendation(regime.strip().upper(), None, None, 0, "NO_RECOMMENDATION",
                f"No strategy has at least {min_observations} regime-specific observations within the drawdown limit.")
        score, key, count = max(eligible, key=lambda row: (row[0], row[2], row[1]))
        return StrategyRecommendation(regime.strip().upper(), key, round(score, 4), int(count), "RESEARCH_CANDIDATE",
            "Evidence-weighted research suggestion only; independent validation and human approval remain mandatory.")
