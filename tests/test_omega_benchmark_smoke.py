"""Smoke-test the benchmark without making timing-dependent CI assertions."""
from pathlib import Path
import runpy

import pytest


def test_omega_benchmark_measures_parity_and_construction_counts():
    path = Path(__file__).resolve().parents[1] / "scripts" / "benchmark_omega_strategy_reuse.py"
    benchmark = runpy.run_path(str(path))["benchmark_strategy"]
    result = benchmark("sma", bars=100, repeats=1)
    assert result["signal_parity"] is True
    assert result["legacy_constructions"] == 100
    assert result["reused_constructions"] == 1
    assert len(result["signal_sha256"]) == 64
    assert result["legacy_median_ms"] >= 0
    assert result["reused_median_ms"] >= 0
    with pytest.raises(ValueError):
        benchmark("sma", bars=2001, repeats=1)
