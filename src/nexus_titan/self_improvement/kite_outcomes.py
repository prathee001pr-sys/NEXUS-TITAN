"""Observe settled synthetic portfolio results without promotion or weight changes."""
from collections import defaultdict
from decimal import Decimal
import json

from nexus_titan.operations.kite_portfolio import SyntheticPortfolio, digest, require
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore

TOPIC = "synthetic-option-outcome-v1"


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def checkpoint_outcomes(portfolio, store, *, expected_tip):
    """Repeat after interruption. A changed portfolio requires a fresh tip."""
    require(type(portfolio) is SyntheticPortfolio and type(store) is LearningStore,
            "Local portfolio and learning store required")
    report = portfolio.report()
    require(report["tip"] == expected_tip and report["synthetic"] is True and
            report["broker_orders_transmitted"] == 0 and not report["paper_order_authorized"]
            and not report["strategy_promotion_authorized"], "Unexpected replay evidence")
    records, groups = [], defaultdict(list)
    for trade in report["closed"]:
        require(sum(f["units"] for f in trade["fills"]) == trade["units"], "Incomplete close")
        net, fees = Decimal(trade["net"]), Decimal(trade["fees"])
        reason = ("COST_DRAG" if net <= 0 < net+fees else "LOSS_REVIEW" if net < 0
                  else "BREAKEVEN" if not net else "POSITIVE_SAMPLE")
        identity = digest(_json([TOPIC, portfolio.pin, trade["origin"], trade["revision"]]))
        payload = dict(trade=trade, diagnostic=reason, synthetic=True, independent_market_evidence=False,
                       promotion_authorized=False, live_trading_authorized=False, weight_change_authorized=False)
        records.append(LearningRecord("sim-outcome:"+identity, TOPIC, _json(payload),
                                      "SYNTHETIC_KITE_REPLAY", trade["closed"], 0.0,
                                      _json(dict(portfolio=portfolio.pin, master=portfolio.master.sha256,
                                                 outcome=digest(_json(payload)))),
                                      ("synthetic", "review-only", reason)))
        groups[(trade["revision"], trade["regime"], portfolio.master.resolve(trade["contract"]).kind)].append((net,fees))
    summaries = []
    for (rev, regime, kind), entries in sorted(groups.items()):
        total = sum(n for n,f in entries)
        fees = sum(f for n,f in entries)
        summaries.append(dict(revision=rev, regime=regime, kind=kind, count=len(entries),
                              net=str(total), fees=str(fees), expectancy=str(total/len(entries)),
                              next_review="CHECK_COSTS" if total <= 0 < total+fees else
                              "CHECK_LOSSES" if total < 0 else "REQUIRE_INDEPENDENT_VALIDATION"))
    added = store.add_learnings_once(records) if records else 0
    return dict(schema=TOPIC, tip=expected_tip, closed=len(records), added=added,
                existing=len(records)-added, open_positions=len(report["positions"]),
                groups=summaries, synthetic=True, broker_orders_transmitted=0,
                independent_evidence_count=0, strategy_promotion_authorized=False,
                paper_order_authorized=False, live_trading_authorized=False)


class OutcomeRecorder:
    """Retry-safe bridge. Recover a committed close after a separate store failure."""

    def __init__(self, portfolio, store):
        self.portfolio = portfolio
        self.store = store
        self.latest = self.recover()

    def recover(self):
        report = self.portfolio.report()
        self.latest = checkpoint_outcomes(self.portfolio, self.store, expected_tip=report["tip"])
        return self.latest

    def tick(self, *args, **kwargs):
        report = self.portfolio.tick(*args, **kwargs)
        if len(report["closed"]) != self.latest["closed"]:
            self.latest = checkpoint_outcomes(self.portfolio, self.store, expected_tip=report["tip"])
        return report
