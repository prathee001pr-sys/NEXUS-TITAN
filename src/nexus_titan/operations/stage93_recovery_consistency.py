"""Stage93: read-only restart/recovery consistency between signed history and ledger."""
from dataclasses import dataclass
import re

_SHA = re.compile(r'[0-9a-f]{64}\Z')
from nexus_titan.operations.stage90_signed_valuation_history import Stage90ValuationHistoryAudit
from nexus_titan.operations.isolated_atomic_execution_book import Stage83LocalSyntheticLedgerSnapshot
from nexus_titan.operations.stage92_accounting_reconciliation import reconcile_stage92

@dataclass(frozen=True)
class Stage93RecoveryAudit:
    consistent: bool
    reasons: tuple[str, ...]
    orders_replayed: bool = False
    live_trading_allowed: bool = False

def inspect_stage93_recovery(history: Stage90ValuationHistoryAudit, snapshot: Stage83LocalSyntheticLedgerSnapshot) -> Stage93RecoveryAudit:
    if not isinstance(history, Stage90ValuationHistoryAudit) or not isinstance(snapshot, Stage83LocalSyntheticLedgerSnapshot):
        raise TypeError("Audited history and typed snapshot required")
    reasons = list(reconcile_stage92(snapshot).discrepancies)
    if type(history.checkpoint_count) is not int or not 1 <= history.checkpoint_count <= 512:
        reasons.append("NO_HISTORY_HEAD")
    if (any(type(v) is not str or not _SHA.fullmatch(v) for v in
            (history.ledger_scope_sha256, snapshot.ledger_scope_sha256,
             history.last_journal_tip, snapshot.journal_tip, history.last_checkpoint_sha256))
            or any(type(v) is not int or v < 0 for v in
                   (history.last_journal_revision, snapshot.journal_revision, snapshot.risk_revision))
            or type(snapshot.kill_switch_active) is not bool):
        reasons.append("INVALID_JOURNAL_METADATA")
    if history.account_id != snapshot.account_id or history.ledger_scope_sha256 != snapshot.ledger_scope_sha256:
        reasons.append("ACCOUNT_SCOPE_MISMATCH")
    if history.last_journal_revision != snapshot.journal_revision or history.last_journal_tip != snapshot.journal_tip:
        reasons.append("JOURNAL_HEAD_MISMATCH")
    if (history.live_trading_enabled is not False or type(history.broker_orders_transmitted) is not int
            or history.broker_orders_transmitted != 0):
        reasons.append("UNEXPECTED_LIVE_ACTIVITY")
    return Stage93RecoveryAudit(not reasons, tuple(reasons))
