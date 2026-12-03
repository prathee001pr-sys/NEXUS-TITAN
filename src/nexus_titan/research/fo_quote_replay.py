"""Replay two preselected observations of one long option against a local depth file."""
from __future__ import annotations

from dataclasses import asdict
from datetime import timezone
from decimal import Decimal

from nexus_titan.cost.charges import IndianCostConfig, validate_indian_cost_config
from nexus_titan.data.fo_manifest import aware_time, iso_date, require_fields
from nexus_titan.simulation.options_order_reconciliation import ResearchFillEvent, reconcile_options_research_order
from nexus_titan.simulation.options_research_execution import OptionDisplayedDepth, simulate_historical_option_fill
from nexus_titan.virtual.microstructure import MicrostructureConfig


class QuoteReplayError(ValueError):
    """A public reason code, safe to expose without printing local data."""


_COST_FIELDS = ("brokerage_pct", "brokerage_flat_cap", "gst_pct", "sebi_per_crore",
                "stt_options_sell_pct", "exchange_turnover_options_pct", "stamp_duty_options_pct")


def _schedule(raw, session_date):
    try:
        require_fields(raw, ("version", "effective_from", "effective_to", "source_reference", *_COST_FIELDS))
        if (type(raw["source_reference"]) is not str or not raw["source_reference"].strip()
                or not iso_date(raw["effective_from"]) <= session_date <= iso_date(raw["effective_to"])):
            raise ValueError("source or effective window")
        costs = IndianCostConfig(version=raw["version"], effective_date=raw["effective_from"],
                                 **{key: raw[key] for key in _COST_FIELDS})
        validate_indian_cost_config(costs)
    except (ValueError, TypeError) as exc:
        raise QuoteReplayError("REPLAY_COST_SCHEDULE") from exc
    return costs


def _paise(rupees):
    amount = Decimal(str(rupees)) * 100
    if not amount.is_finite() or amount != amount.to_integral_value():
        raise QuoteReplayError("REPLAY_MONEY_PRECISION")
    return int(amount)


def _match_depth(row, observation, snapshot, strike, kind, source, model):
    require_fields(row, ("snapshot_sha256", "as_of", "bid_price", "ask_price", "bid_quantity", "ask_quantity"))
    quotes = [q for q in snapshot.quotes if q.strike == strike and q.option_type == kind]
    if len(quotes) != 1:
        raise QuoteReplayError("REPLAY_CONTRACT_QUOTE")
    quote = quotes[0]
    as_of = aware_time(row["as_of"])
    age_ms = (observation.option_observed_at - as_of).total_seconds() * 1000
    if (row["snapshot_sha256"] != snapshot.sha256 or snapshot.sha256 != observation.option_snapshot_sha256
            or as_of != aware_time(quote.timestamp) or not 0 <= age_ms <= model.max_quote_age_ms
            or observation.futures_bar_closed_at > as_of):
        raise QuoteReplayError("REPLAY_QUOTE_TIME_OR_HASH")
    if (type(row["bid_price"]) not in (int, float) or row["bid_price"] != quote.bid
            or type(row["ask_price"]) not in (int, float) or row["ask_price"] != quote.ask):
        raise QuoteReplayError("REPLAY_DEPTH_PRICE_LEVEL")
    for key in ("bid_quantity", "ask_quantity"):
        if type(row[key]) is not int or not 0 <= row[key] <= 10**9:
            raise QuoteReplayError("REPLAY_DEPTH_QUANTITY")
    return OptionDisplayedDepth(as_of, row["bid_quantity"], row["ask_quantity"], source, True)


def _leg(side, *, observation, depth, lots, cash_paise, inventory, history, partition, strike, kind, costs, model):
    fragment = simulate_historical_option_fill(
        history, contract=partition.contract, calendar=partition.calendar, observed_at=observation.option_observed_at,
        strike=strike, option_type=kind, side=side, lots=lots, depth=depth, costs=costs, microstructure=model,
    )
    event = ResearchFillEvent(observation.option_snapshot_sha256, observation.option_observed_at, fragment)
    account = reconcile_options_research_order(
        (event,), order_id=side, contract=partition.contract, strike=strike, option_type=kind, side=side,
        requested_lots=lots, starting_cash=cash_paise / 100, starting_inventory_quantity=inventory, cost_config=costs,
    )
    return {
        "status": account.status, "snapshot_sha256": observation.option_snapshot_sha256,
        "observed_at": observation.option_observed_at.isoformat(), "depth_as_of": depth.as_of.astimezone(timezone.utc).isoformat(),
        "futures_closed_at": observation.futures_bar_closed_at.isoformat(),
        "requested_units": account.requested_quantity, "filled_units": account.filled_quantity,
        "unfilled_units": account.remaining_quantity, "notional_paise": _paise(account.filled_notional),
        "fees_paise": _paise(account.conservative_fee_reserve), "shortfall_vs_mid_paise": _paise(account.total_execution_shortfall),
        "cash_after_paise": _paise(account.projected_cash), "inventory_after_units": account.projected_inventory_quantity,
    }


def replay_local_option_quotes(plan, depth, *, partitions, catalog, aligned):
    """Project one entry and at most one exit. All inputs belong to the same inspected intake."""
    require_fields(plan, ("schema", "dataset_id", "strike", "option_type", "lots", "starting_cash_paise",
                          "entry_at", "exit_at", "depth_file", "depth_sha256", "cost_schedule"))
    strike, kind, lots, starting = (plan[k] for k in ("strike", "option_type", "lots", "starting_cash_paise"))
    if (plan["schema"] != "titan.fo.quote-replay.v1" or type(strike) not in (int, float) or not 0 < strike <= 10**9
            or kind not in ("CE", "PE") or type(lots) is not int or lots < 1
            or type(starting) is not int or not 1 <= starting <= 10**15):
        raise QuoteReplayError("REPLAY_PLAN")
    dataset_id = plan["dataset_id"]
    candidates = [(p, r.history) for p, r in zip(partitions, catalog.partitions, strict=True)
                  if p.declaration.dataset_id == r.preflight.dataset_id == dataset_id]
    if len(candidates) != 1:
        raise QuoteReplayError("REPLAY_DATASET")
    partition, history = candidates[0]
    contract = partition.contract
    entry_at, exit_at = (aware_time(plan[k]) for k in ("entry_at", "exit_at"))
    session_date = entry_at.astimezone(partition.calendar.zone).date()
    if entry_at >= exit_at or exit_at.astimezone(partition.calendar.zone).date() != session_date:
        raise QuoteReplayError("REPLAY_OBSERVATION_ORDER")
    costs = _schedule(plan["cost_schedule"], session_date)
    model = MicrostructureConfig()

    require_fields(depth, ("schema", "dataset_id", "underlying", "symbol", "expiry_date", "strike", "option_type",
                           "source_reference", "source_declared_verified", "observations"))
    if (depth["schema"] != "titan.fo.displayed-depth.v1" or depth["dataset_id"] != dataset_id
            or depth["underlying"] != contract.underlying or depth["symbol"] != contract.symbol
            or depth["expiry_date"] != contract.expiry_date.isoformat() or depth["option_type"] != kind
            or type(depth["strike"]) not in (int, float) or depth["strike"] != strike):
        raise QuoteReplayError("REPLAY_DEPTH_INSTRUMENT")
    source = depth["source_reference"]
    records = depth["observations"]
    if (depth["source_declared_verified"] is not True or type(source) is not str or not source.strip()
            or type(records) is not list or len(records) != 2):
        raise QuoteReplayError("REPLAY_DEPTH_EVIDENCE")

    aligned_by_time = {obs.option_observed_at: obs for obs in aligned.observations if obs.option_dataset_id == dataset_id}
    snapshots = {snap.observed_at: snap for snap in history.snapshots}
    matched = []
    for when, row in zip((entry_at, exit_at), records, strict=True):
        if when not in aligned_by_time or when not in snapshots:
            raise QuoteReplayError("REPLAY_OBSERVATION_MISSING")
        obs = aligned_by_time[when]
        book = _match_depth(row, obs, snapshots[when], strike, kind, source, model)
        matched.append((obs, book))
    (entry_obs, entry_book), (exit_obs, exit_book) = matched
    if exit_book.as_of <= entry_at:
        raise QuoteReplayError("REPLAY_OBSERVATION_ORDER")

    common = dict(history=history, partition=partition, strike=strike, kind=kind, costs=costs, model=model)
    entry = _leg("BUY", observation=entry_obs, depth=entry_book, lots=lots, cash_paise=starting, inventory=0, **common)
    bought = entry["filled_units"]
    entry_cost = entry["notional_paise"] + entry["fees_paise"]
    if entry["cash_after_paise"] != starting - entry_cost or entry["inventory_after_units"] != bought:
        raise QuoteReplayError("REPLAY_ACCOUNT_RECONCILIATION")
    exit_leg = None
    sold = proceeds = closed_basis = 0
    cash = entry["cash_after_paise"]
    if bought:
        exit_leg = _leg("SELL", observation=exit_obs, depth=exit_book, lots=bought // contract.lot_size,
                        cash_paise=cash, inventory=bought, **common)
        sold = exit_leg["filled_units"]
        proceeds = exit_leg["notional_paise"] - exit_leg["fees_paise"]
        # One purchased lot of inventory at one unit cost. Keep residual paise with the open units.
        closed_basis = entry_cost * sold // bought
        cash += proceeds
        if cash != exit_leg["cash_after_paise"] or bought - sold != exit_leg["inventory_after_units"]:
            raise QuoteReplayError("REPLAY_ACCOUNT_RECONCILIATION")
    remaining_units = bought - sold
    realized = proceeds - closed_basis if sold else None
    return {
        "schema": "titan.fo.quote-replay-report.v1",
        "status": "NO_ENTRY_FILL" if not bought else "OPEN_POSITION" if remaining_units else "POSITION_CLOSED",
        "underlying": contract.underlying, "expiry_date": contract.expiry_date.isoformat(), "option_type": kind,
        "strike": strike, "lot_size": contract.lot_size, "entry": entry, "exit": exit_leg,
        "starting_cash_paise": starting, "ending_cash_paise": cash, "remaining_units": remaining_units,
        "remaining_cost_basis_paise": entry_cost - closed_basis, "realized_net_pnl_paise": realized,
        "closed_trade_net_pnl_paise": realized if bought and not remaining_units else None,
        "estimated_fees_paise": entry["fees_paise"] + (exit_leg["fees_paise"] if exit_leg else 0),
        "alignment_sha256": aligned.input_alignment_sha256, "cost_schedule_version": costs.version,
        "cost_effective_from": costs.effective_date, "cost_effective_to": plan["cost_schedule"]["effective_to"],
        "microstructure_model": asdict(model), "market_depth_authenticated": False,
        "broker_costs_reconciled": False, "actual_fills_verified": False, "strategy_performance_verified": False,
        "paper_order_authorized": False, "live_trading_authorized": False, "broker_orders_transmitted": 0,
    }
