"""Stage 170: evidence gate for offline backtest review, never live authorization."""
from dataclasses import dataclass
from decimal import Decimal
from .stage166_backtest_alignment import AlignmentReceipt
from .stage167_execution_fill_bounds import FillReceipt
from .stage168_trade_reconciliation import ReconciliationReceipt
from .stage169_performance_sanity import PerformanceReceipt

@dataclass(frozen=True)
class EvidenceReceipt:
    accepted_for_offline_review: bool
    blockers: tuple[str, ...]

def evaluate_backtest_evidence(*, alignment: AlignmentReceipt, fill: FillReceipt,
                               reconciliation: ReconciliationReceipt, performance: PerformanceReceipt,
                               dataset_verified: bool, live_requested: bool = False) -> EvidenceReceipt:
    def clean(receipt, kind):
        return (type(receipt) is kind and receipt.accepted is True
                and type(receipt.errors) is tuple and not receipt.errors)

    def finite(value):
        return type(value) is Decimal and value.is_finite()

    checks = {'alignment': clean(alignment, AlignmentReceipt),
              'fill': clean(fill, FillReceipt),
              'reconciliation': clean(reconciliation, ReconciliationReceipt)
                  and finite(reconciliation.filled) and 0 < reconciliation.filled < Decimal('1e18'),
              'performance': clean(performance, PerformanceReceipt)
                  and finite(performance.net_pnl) and performance.net_pnl.copy_abs() < Decimal('1e22'),
              'dataset': dataset_verified is True,
              'live trading prohibited': live_requested is False}
    blockers = tuple(name for name, passed in checks.items() if not passed)
    return EvidenceReceipt(not blockers, blockers)
