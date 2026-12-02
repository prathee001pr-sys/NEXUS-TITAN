"""Stage91: conservative read-only eligibility for synthetic research reports."""
from dataclasses import dataclass
import math
from nexus_titan.operations.stage90_signed_valuation_history import Stage90ValuationHistoryAudit

@dataclass(frozen=True)
class Stage91Eligibility:
    exploratory_drawdown_allowed: bool
    official_performance_allowed: bool
    live_trading_allowed: bool
    reasons: tuple[str, ...]

def evaluate_stage91(audit: Stage90ValuationHistoryAudit) -> Stage91Eligibility:
    if not isinstance(audit, Stage90ValuationHistoryAudit):
        raise TypeError("Stage90 audited evidence required")
    reasons = []
    if audit.eligible_for_exploratory_synthetic_drawdown is not True:
        reasons.append("INSUFFICIENT_SYNTHETIC_HISTORY")
    if audit.real_market_evidence_verified is not False or audit.independently_replayed_historical_journal is not False:
        reasons.append("UNSUPPORTED_EVIDENCE_CLAIM")
    if (audit.live_trading_enabled is not False or type(audit.broker_orders_transmitted) is not int
            or audit.broker_orders_transmitted != 0):
        reasons.append("LIVE_ACTIVITY_FORBIDDEN")
    if audit.profit_factor is not None or audit.expectancy_cents is not None:
        reasons.append("OFFICIAL_METRIC_NOT_AUTHORIZED")
    if audit.eligible_for_exploratory_synthetic_drawdown is True:
        metric = audit.exploratory_synthetic_drawdown_percent
        if metric is None:
            reasons.append("MISSING_EXPLORATORY_METRIC")
        elif type(metric) not in (int, float) or not 0 <= metric <= 100 or not math.isfinite(metric):
            reasons.append("INVALID_EXPLORATORY_METRIC")
        if (type(audit.checkpoint_count) is not int or not 1 <= audit.checkpoint_count <= 512
                or type(audit.first_epoch) is not int or type(audit.last_epoch) is not int
                or not 0 < audit.first_epoch < audit.last_epoch):
            reasons.append("INVALID_HISTORY_BOUNDS")
    return Stage91Eligibility(not reasons and audit.eligible_for_exploratory_synthetic_drawdown is True, False, False, tuple(reasons))
