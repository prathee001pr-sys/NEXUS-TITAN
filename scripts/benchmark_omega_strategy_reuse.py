"""Reproducible local benchmark for the stateless built-in research evaluator.

Run from the repository with PYTHONPATH=src python scripts/benchmark_omega_strategy_reuse.py.
No network, account, credentials, or broker integration is used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import statistics
import time

from nexus_titan.research.v6_strategies import AVAILABLE_STRATEGIES


def benchmark_strategy(key: str, bars: int = 300, repeats: int = 3) -> dict:
    if (key not in AVAILABLE_STRATEGIES or type(bars) is not int or not 100 <= bars <= 2000
            or type(repeats) is not int or not 1 <= repeats <= 7):
        raise ValueError("Invalid bounded benchmark scope")
    candles = []
    for i in range(bars):
        price = 100 + i * 0.03 + 8 * math.sin(i / 5)
        candles.append({"open": price, "close": price, "high": price + 1,
                        "low": price - 1, "volume": 1000})
    factory = AVAILABLE_STRATEGIES[key]

    def measure(reuse):
        constructions = 0
        started = time.perf_counter_ns()
        if reuse:
            strategy = factory()
            constructions += 1
            signals = [strategy.get_signal(i, candles) for i in range(bars)]
        else:
            signals = []
            for i in range(bars):
                signals.append(factory().get_signal(i, candles))
                constructions += 1
        elapsed_ms = (time.perf_counter_ns() - started) / 1e6
        return signals, elapsed_ms, constructions

    reference = None
    timings = {False: [], True: []}
    counts = {}
    # Alternate ordering to reduce warm-cache and ordering bias.
    for repeat in range(repeats):
        for reuse in ((False, True) if repeat % 2 == 0 else (True, False)):
            signals, elapsed, count = measure(reuse)
            if reference is None:
                reference = signals
            if signals != reference:
                raise RuntimeError("Strategy signal parity failed")
            timings[reuse].append(elapsed)
            counts[reuse] = count
    old = statistics.median(timings[False])
    new = statistics.median(timings[True])
    return {"strategy": key, "bars": bars, "repeats": repeats,
            "signal_sha256": hashlib.sha256(json.dumps(reference).encode()).hexdigest(),
            "signal_parity": True, "legacy_constructions": counts[False],
            "reused_constructions": counts[True],
            "legacy_median_ms": old, "reused_median_ms": new,
            "measured_speed_ratio": old / new if new > 0 else None,
            "scope": "synthetic signal evaluation only; not full backtest or trading performance"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bars", type=int, default=300)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    report = {"schema": "titan.omega.strategy-reuse-benchmark.v1",
              "python": platform.python_version(), "platform": platform.system(),
              "machine": platform.machine(), "clock": "perf_counter_ns",
              "results": [benchmark_strategy(key, args.bars, args.repeats)
                          for key in AVAILABLE_STRATEGIES],
              "live_trading_authorized": False}
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
