"""Bounded multi-family discovery reusing durable research-only evolution trials."""
from . import parameter_evolution as evo
from .research_campaign import PRIORITY, _digest, _normalize

SCHEMA = "titan.evolve.multi-family-discovery.v1"


def run_strategy_discovery(store, candles, *, data_sha256: str, contract_id: str,
                           instrument_type: str, instrument_lot_size: int,
                           starting_capital: float, stop_loss_pct: float,
                           risk_per_trade_pct: float = 1.0, fee_per_side: float = 20.0,
                           slippage_per_side: float = 2.0, min_oos_trades: int = 30,
                           families=None, max_new_trials_per_family: int = 1):
    """Advance every requested family, with at most eight new mutations per call.

    Baseline evaluations are additional. Each family retains its own baseline;
    no cross-family winner is inferred. Durable trials are reused on restart.
    Candidates are retrospective and need a separate frozen holdout review.
    """
    requested = PRIORITY if families is None else families
    if (type(requested) not in (list, tuple) or not 1 <= len(requested) <= len(PRIORITY)
            or any(type(f) is not str or f not in PRIORITY or f not in evo.AXES
                   for f in requested) or len(set(requested)) != len(requested)):
        raise ValueError("A unique, allow-listed discovery family set is required")
    if (type(max_new_trials_per_family) is not int
            or not 1 <= max_new_trials_per_family <= 4
            or len(requested) * max_new_trials_per_family > 8):
        raise ValueError("Discovery budget exceeds eight mutation trials per call")
    order = [f for f in PRIORITY if f in requested]
    data = _normalize(candles)
    if _digest(data) != data_sha256:
        raise ValueError("Discovery candle digest mismatch")
    settings = dict(data_sha256=data_sha256, contract_id=contract_id,
                    instrument_type=instrument_type, instrument_lot_size=instrument_lot_size,
                    starting_capital=starting_capital, stop_loss_pct=stop_loss_pct,
                    risk_per_trade_pct=risk_per_trade_pct, fee_per_side=fee_per_side,
                    slippage_per_side=slippage_per_side, min_oos_trades=min_oos_trades)
    reports = [evo.run_parameter_evolution(store, data, family=family,
                max_new_trials=max_new_trials_per_family, **settings) for family in order]
    campaign_id = _digest([SCHEMA, [[f, r["campaign_id"]] for f, r in zip(order, reports)]])
    complete = all(r["status"] == "COMPLETE" for r in reports)
    candidates = []
    if complete:
        for family, report in zip(order, reports):
            by_id = {t["trial_id"]: t for t in report["results"]}
            for identity in report["pareto_trial_ids"]:
                trial = by_id[identity]
                candidates.append({"family": family, "campaign_id": report["campaign_id"],
                                   "trial_id": identity, "parameters": trial["spec"]["parameters"],
                                   "review": trial["review"]})
    return {"schema": SCHEMA, "campaign_id": campaign_id,
            "status": "COMPLETE" if complete else "PARTIAL",
            "family_order": order, "families_complete": sum(r["status"] == "COMPLETE" for r in reports),
            "new_trials": sum(r["new_trials"] for r in reports),
            "reused_trials": sum(r["reused_trials"] for r in reports),
            "family_reports": reports, "research_candidates": candidates,
            "selection_policy": "FAMILY_LOCAL_PARETO_NO_CROSS_FAMILY_WINNER",
            "disposition": ("DISCOVERY_INCOMPLETE" if not complete else
                            "FURTHER_RESEARCH_ONLY" if candidates else "NO_ELIGIBLE_CANDIDATE"),
            "independent_test_verified": False, "strategy_promotion_authorized": False,
            "paper_order_authorized": False, "live_trading_authorized": False,
            "broker_orders_transmitted": 0}
