"""Stage95: connect existing validated research to the selected CE/PE journal.

No broker adapter, credential loading, authority creation or live switch exists.
The caller's independent test controller supplies every signed risk/close permit.
The permission flags are local instructions, not authenticated human identity.
"""
from dataclasses import asdict, dataclass
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
from datetime import timedelta

from nexus_titan.cost.charges import IndianCostConfig, calculate_indian_trade_costs
from nexus_titan.operations.fo_risk_boundary import SyntheticFOOperation, SyntheticFORiskBoundary
from nexus_titan.operations.stage96_accounting_review import FOAccountingBlocked, reconcile_fo_snapshot
from nexus_titan.operations.paper_controls import PaperAccess, PaperOperationBlocked
from nexus_titan.operations.synthetic_fo_execution import SyntheticFOExecutionGateway
from nexus_titan.operations.synthetic_option_positions import SyntheticCloseRequest
from nexus_titan.operations.synthetic_fo_research import assess_synthetic_fo_research
from nexus_titan.intelligence.consensus import SignalProposal
from nexus_titan.research.signal_engine import generate_signal


def assess_fo_strategy(*, boundary, futures, aligned, options, evolve,
                      confirmation, risk_request, now):
    """SMA on completed underlying bars plus an explicit second evidence lane.

    Rising underlying can propose a long CE; falling can propose a long PE.
    A caller-supplied confirmation is still untrusted research input. Neither
    this result nor a local permission flag can issue an execution permit.
    """
    contract = boundary.position_contract(options.symbol)
    step = timedelta(minutes=int(futures.timeframe[:-1]))
    closes = [float(bar.close) for bar in futures.candles
              if bar.timestamp + step <= options.observation_time]
    signal = generate_signal(closes)
    wanted = 'BUY' if contract['option_type']=='CE' else 'SELL'
    action = 'BUY' if signal.action==wanted else 'HOLD'
    strategy = SignalProposal('SMA_RULE',action,signal.reason,futures.file_sha256,
                              'Underlying SMA direction reverses or data/risk quality fails')
    if not isinstance(confirmation, SignalProposal) or confirmation.specialist_id=='SMA_RULE':
        raise PaperOperationBlocked("A distinct, explicit confirmation lane is required")
    return assess_synthetic_fo_research(
        futures=futures, aligned=aligned, options=options, evolve=evolve,
        proposals=(strategy,confirmation),risk_request=risk_request,now=now,
    )


@dataclass(frozen=True, slots=True)
class PaperExecutionAssumptions:
    slippage_ticks: int = 1
    max_spread_ticks: int = 10

    def __post_init__(self):
        if (type(self.slippage_ticks) is not int or not 0 <= self.slippage_ticks <= 100
                or type(self.max_spread_ticks) is not int
                or not 1 <= self.max_spread_ticks <= 100):
            raise PaperOperationBlocked("Bounded integer execution assumptions required")

    def price(self, side, bid, ask, tick):
        if (type(side) is not str or side not in ("BUY", "SELL")
                or any(type(x) is not int or not 0 < x <= 10**12 for x in (bid, ask, tick))
                or bid > ask or bid % tick or ask % tick
                or ask - bid > self.max_spread_ticks * tick):
            raise PaperOperationBlocked("Invalid, crossed, off-tick or excessive-spread quote")
        value = ask + self.slippage_ticks*tick if side == "BUY" else bid-self.slippage_ticks*tick
        if not 0 < value <= 10**12:
            raise PaperOperationBlocked("Slippage leaves no bounded positive execution price")
        return value


class FOClosedTradePipeline:
    def __init__(self, gateway: SyntheticFOExecutionGateway, *, boundary: SyntheticFORiskBoundary,
                 access: PaperAccess, costs: IndianCostConfig = IndianCostConfig(),
                 execution: PaperExecutionAssumptions = PaperExecutionAssumptions()):
        if (not isinstance(gateway, SyntheticFOExecutionGateway)
                or not isinstance(boundary, SyntheticFORiskBoundary)
                or gateway.boundary_sha256 != boundary.digest
                or not isinstance(access, PaperAccess)
                or not isinstance(costs, IndianCostConfig)
                or not isinstance(execution, PaperExecutionAssumptions)):
            raise PaperOperationBlocked("Explicit matching selected F&O account and paper policies required")
        self.gateway, self.boundary, self.access = gateway, boundary, access
        self.costs, self.execution = costs, execution

    def terms(self, *, symbol, side, quantity, bid_cents, ask_cents):
        contract = self.boundary.position_contract(symbol)  # CE/PE only; futures fail closed.
        if type(quantity) is not int or not 0 < quantity <= 10000:
            raise PaperOperationBlocked("Positive bounded whole-unit fill quantity required")
        if quantity % contract["lot_size"]:
            raise PaperOperationBlocked("Paper execution quantity must be a multiple of the pinned contract lot")
        price = self.execution.price(side, bid_cents, ask_cents, contract['tick_cents'])
        costs = calculate_indian_trade_costs(side, price/100, quantity, 'OPTIONS', self.costs)
        # Fee conversion must not inherit a caller's mutable Decimal precision.
        with localcontext(Context(prec=40)):
            cents = int((Decimal(str(costs.total_charges))*100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        return price, cents, costs

    def open(self, operation, *, assessment, risk_permit, human_approved=False, autonomous=False):
        self.access.require(human_approved=human_approved, autonomous=autonomous)
        return self.gateway.apply_assessed_open(operation, assessment=assessment, risk_permit=risk_permit)

    def fill(self, operation, *, risk_permit, bid_cents, ask_cents, available_quantity,
             human_approved=False, autonomous=False):
        self.access.require(human_approved=human_approved, autonomous=autonomous)
        if not isinstance(operation, SyntheticFOOperation) or operation.kind != 'FILL':
            raise PaperOperationBlocked("Typed fill operation required")
        if (type(available_quantity) is not int or not 0 < available_quantity <= 10000
                or operation.quantity > available_quantity):
            raise PaperOperationBlocked("Synthetic fill exceeds declared available liquidity")
        matches = [o for o in self.gateway.snapshot().orders if o.order_id == operation.order_id]
        if len(matches) != 1:
            raise PaperOperationBlocked("An existing selected order is required")
        price, fee, _ = self.terms(symbol=matches[0].symbol, side='BUY', quantity=operation.quantity,
                                 bid_cents=bid_cents, ask_cents=ask_cents)
        if (operation.price_cents, operation.fee_cents) != (price, fee):
            raise PaperOperationBlocked("Fill must include configured spread, slippage and charges")
        return self.gateway.apply(operation, risk_permit=risk_permit)

    def close(self, request, *, authorization, bid_cents, ask_cents):
        # Signed reduce-only exits stay available after an emergency stop.
        if not isinstance(request, SyntheticCloseRequest):
            raise PaperOperationBlocked("Typed signed reduce-only close required")
        price, fee, _ = self.terms(symbol=request.symbol, side='SELL', quantity=request.quantity,
                                 bid_cents=bid_cents, ask_cents=ask_cents)
        if (request.price_cents, request.fee_cents) != (price, fee):
            raise PaperOperationBlocked("Close must include configured execution costs")
        return self.gateway.close_position(request, authorization=authorization)

    def cancel(self, operation):
        if not isinstance(operation, SyntheticFOOperation) or operation.kind != 'CANCEL':
            raise PaperOperationBlocked("Only cancellation reduces an unfilled reservation")
        return self.gateway.apply(operation)

    def dashboard(self):
        snapshot = self.gateway.snapshot()  # One durable revision for every number.
        try:
            reconcile_fo_snapshot(snapshot)
        except FOAccountingBlocked as exc:
            raise PaperOperationBlocked("Paper account reconciliation failed") from exc
        report = self.gateway._performance(snapshot)
        return {
            'schema_version': 1, 'market': 'INDIAN_FO', 'currency': 'INR',
            'source': 'SYNTHETIC_SQLITE_JOURNAL', 'account': asdict(snapshot),
            'performance': asdict(report), 'cost_schedule': asdict(self.costs),
            'execution_assumptions': asdict(self.execution),
            'paper_controls': asdict(self.access), 'live_trading_enabled': False,
            'real_market_shadow_validated': False, 'broker_orders_transmitted': 0,
        }

    def record_closed_experience(self, store):
        """Project finalized synthetic order economics into a separately supplied research store."""
        import json
        from datetime import datetime, timezone
        from nexus_titan.research.fo_regime_review import _digest
        from nexus_titan.self_improvement.engine import LearningRecord

        snapshot = self.gateway.snapshot()
        review = reconcile_fo_snapshot(snapshot)
        scope = "fo-synthetic-closed-order-v1"
        records, trials = [], []
        diagnostics = {}
        timestamp = datetime.now(timezone.utc).isoformat()
        for order in snapshot.orders:
            if order.open_quantity or order.open_hold_cents or not order.closed_quantity:
                continue
            if order.closed_quantity != order.filled_quantity:
                raise PaperOperationBlocked("Closed quantity does not reconcile")
            fees = order.entry_fees_cents + order.exit_fees_cents
            gross, net = order.realized_gross_pnl_cents, order.realized_net_pnl_cents
            if gross - fees != net:
                raise PaperOperationBlocked("Closed order fees do not reconcile")
            bucket = diagnostics.setdefault(order.underlying, {
                "closed_orders": 0, "net_wins": 0, "net_losses": 0, "fee_reversals": 0,
                "gross_paise": 0, "fees_paise": 0, "net_paise": 0,
            })
            bucket["closed_orders"] += 1
            bucket["net_wins"] += net > 0
            bucket["net_losses"] += net < 0
            bucket["fee_reversals"] += gross > 0 > net
            bucket["gross_paise"] += gross
            bucket["fees_paise"] += fees
            bucket["net_paise"] += net
            # Controlled stress holds the recorded fee schedule fixed and
            # subtracts one extra adverse tick on each side of the round trip.
            tick = self.boundary.position_contract(order.symbol)["tick_cents"]
            stressed = net - 2 * tick * order.closed_quantity
            trials.append({"title": f"Review {order.underlying} execution sensitivity",
                           "hypothesis": "Net result stays positive with one more adverse tick per side at fixed fees.",
                           "metric": "synthetic_net_paise", "samples": 1, "before": net, "after": stressed,
                           "tick_paise": tick, "underlying": order.underlying,
                           "reasons": ["NON_POSITIVE_STRESSED_NET"] if stressed <= 0 else []})
            identity = _digest([scope, snapshot.ledger_scope_sha256, order.order_id])
            content = {"scope": scope, "contract_sha256": order.contract_sha256,
                       "closed_quantity": order.closed_quantity, "gross_paise": gross,
                       "fees_paise": fees, "net_paise": net, "net_loss": net < 0,
                       "fees_turned_gain_into_loss": gross > 0 and net < 0,
                       "order_evidence_sha256": _digest(asdict(order)),
                       "simulated": True, "strategy_promotion_authorized": False}
            records.append(LearningRecord(identity, scope, json.dumps(content, sort_keys=True),
                                          _digest(content), timestamp, 0.0,
                                          "Signed local simulation; realized fees and cash reconciled.",
                                          ("INDIAN_FO", "synthetic", "closed-order", "no-promotion")))
        if len(records) != review.closed_position_count:
            raise PaperOperationBlocked("Closed order inventory does not reconcile")
        for bucket in diagnostics.values():
            bucket["review_reasons"] = []
            if bucket["fee_reversals"]:
                bucket["review_reasons"].append("GROSS_GAIN_ERASED_BY_COSTS")
            if bucket["net_paise"] < 0:
                bucket["review_reasons"].append("NEGATIVE_NET_RESULT")
        added, trial_ids = store.checkpoint_closed_trials(records, trials)
        return {"eligible": len(records), "added": added, "trial_ids": trial_ids,
                "learning_ids": [r.learning_id for r in records],
                "closed_by_underlying": diagnostics, "simulated": True,
                "independent_evidence_count": 0, "strategy_promotion_authorized": False,
                "source_journal_revision": review.journal_revision,
                "source_journal_sha256": review.journal_sha256}
