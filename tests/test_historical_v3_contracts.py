from datetime import date, datetime, timezone
import pytest
from nexus_titan.historical_v3.contracts import (
    Contract,
    Fill,
    rollover,
    cash_settle_long_option,
)
from nexus_titan.ai_agents.agent_system import DeterministicRiskVetoAgent


def when(d, h=9):
    return datetime(2020, 9, d, h, 0, tzinfo=timezone.utc)


def contract(kind="FUTURES", expiry=24, **kw):
    return Contract(
        "NIFTY", kind, date(2020, 8, 1), date(2020, 9, expiry), 75, "test terms", **kw
    )


@pytest.mark.parametrize(
    "kind,extra",
    [
        ("FUTURES", dict(right="PE")),
        ("OPTIONS", dict(right="CE")),
        ("OPTIONS", dict(right="AA", strike=100)),
        ("OPTIONS", dict(right="PE", strike=float("nan"))),
    ],
)
def test_invalid(kind, extra):
    with pytest.raises(ValueError):
        contract(kind, **extra)


@pytest.mark.parametrize("q", [1, 0, 76, -75, True, 1.5])
def test_lot(q):
    with pytest.raises(ValueError):
        Fill(contract(), when(23), q, 150, 0)


def test_expired():
    with pytest.raises(ValueError):
        Fill(contract(), when(25), 75, 150, 0)


def test_roll():
    a = Fill(contract(), when(22), 75, 100, 1)
    b = Fill(contract(), when(23), 75, 104, 2)
    c = Fill(contract(expiry=30), when(24), 75, 110, 3)
    assert rollover(a, b, c, 10000, 0.2)["realized_net"] == 297
    with pytest.raises(ValueError):
        rollover(a, b, c, 2, 0.2)
    with pytest.raises(ValueError):
        rollover(a, b, b, 10000, 0.2)
    with pytest.raises(ValueError):
        rollover(b, a, c, 10000, 0.2)


@pytest.mark.parametrize(
    "right,index,expected", [("CE", 115, 748), ("PE", 85, 748), ("CE", 99, -377)]
)
def test_settlement(right, index, expected):
    f = Fill(contract("OPTIONS", right=right, strike=100), when(22), 75, 5, 1)
    assert cash_settle_long_option(f, index, when(24, 11), 1, "fixture") == expected
    with pytest.raises(ValueError):
        cash_settle_long_option(f, index, when(24, 9), 1, "fixture")
    with pytest.raises(ValueError):
        cash_settle_long_option(f, index, when(24, 11), 1, "")


def test_existing_independent_veto():
    a, r = DeterministicRiskVetoAgent().evaluate(100000, 0, 0, 4.0, 0, 100, 98)
    assert not r.approved and a.decision == "VETO"


def test_imports_do_not_require_optional_research_stack():
    import subprocess
    import sys
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src"
    probe = """import sys, importlib
sys.path.insert(0,sys.argv[1])
for component in ('data','derivatives','learning','strategies','contracts'):
    importlib.import_module('nexus_titan.historical_v3.'+component)
assert not {'sklearn','pandas','numpy','pyarrow'}.intersection(sys.modules)
"""
    subprocess.run(
        [sys.executable, "-I", "-S", "-c", probe, str(src)], check=True, timeout=20
    )
