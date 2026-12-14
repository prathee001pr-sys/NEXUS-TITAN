from datetime import datetime, timedelta, timezone
from dataclasses import replace

import pytest

from nexus_titan.core.config import Settings
from nexus_titan.core.master_integration import (
    MasterCycleStatus, MasterTradingOrchestrator, register_master_capabilities,
)
from nexus_titan.core.runtime import CoreRuntime
from nexus_titan.intelligence.market_state import MarketStateBuilder
from nexus_titan.intelligence.pipeline import RiskRequest
from nexus_titan.intelligence.consensus import SignalProposal
from nexus_titan.simulation.execution_simulator import ExecutionRequest
from nexus_titan.simulation.digital_twin import StressScenario
from nexus_titan.virtual.order_manager import TradingMode, VirtualAccount


def valid_state():
    now = datetime.now(timezone.utc)
    return MarketStateBuilder().build(
        exchange="NSE", symbol="NIFTY_TEST_FUT", interval="1m",
        event_time=now, ingest_time=now,
        price_volume={"open":100.0,"high":101.0,"low":99.0,"close":100.0,"volume":1000},
        regime={"label":"TEST_REGIME"}, options_flow={"source":"TEST"},
        context={"session":"TEST"}, provenance={"source_id":"fixture:test","dataset":"synthetic_test"},
    )


def proposals():
    return [
        SignalProposal("TREND", "BUY", "Uptrend fixture", "fixture:trend", "Close below 95"),
        SignalProposal("MOMENTUM", "BUY", "Momentum fixture", "fixture:momentum", "Momentum turns negative"),
    ]


def risk_request():
    return RiskRequest(capital=50_000, entry_price=100, stop_price=95,
                       symbol="NIFTY_TEST_FUT", side="BUY", lot_size=1)


def execution_request(*, quantity=1, available=10, latency=0):
    return ExecutionRequest("BUY", quantity, 100, available,
                            spread_bps=2, slippage_bps=1,
                            latency_ms=latency, max_latency_ms=1000)


def test_registry_registers_master_capabilities_lazily_and_idempotently():
    core = CoreRuntime()
    first = register_master_capabilities(core)
    second = register_master_capabilities(core)
    assert "master_trading_orchestrator" in first
    assert second == ()
    assert not core.modules.is_loaded("master_trading_orchestrator")
    orchestrator = core.load_module("master_trading_orchestrator")
    assert isinstance(orchestrator, MasterTradingOrchestrator)
    core.close()


def test_full_cycle_connects_consensus_risk_redteam_and_execution_simulation():
    core = CoreRuntime(settings=Settings(paper_trading_enabled=False))
    orchestrator = MasterTradingOrchestrator(core=core)
    result = orchestrator.run_cycle(
        state=valid_state(), proposals=proposals(), risk_request=risk_request(),
        execution_request=execution_request(), expected_edge_bps=20,
    )
    assert result.status is MasterCycleStatus.SHADOW_FILL_SIMULATED
    assert result.pipeline.risk_approved is True
    assert result.red_team is not None and result.red_team.veto_recommended is False
    assert result.execution is not None and result.execution.status == "FILLED"
    assert result.order_submitted is False and result.live_trading_enabled is False
    assert any(x.action == "master_cycle" for x in core.audit.records())
    core.close()


def test_redteam_veto_blocks_execution():
    orchestrator = MasterTradingOrchestrator()
    result = orchestrator.run_cycle(
        state=valid_state(), proposals=proposals(), risk_request=risk_request(),
        execution_request=ExecutionRequest("BUY", 1, 100, 10, spread_bps=50, slippage_bps=50),
        expected_edge_bps=10,
    )
    assert result.status is MasterCycleStatus.RED_TEAM_VETO
    assert result.execution is None
    orchestrator.close()


def test_conflicting_consensus_fails_closed_before_risk_or_execution():
    opposing = proposals() + [SignalProposal("RISK_OFF", "SELL", "Opposes", "fixture:opposing", "Regime turns bullish")]
    orchestrator = MasterTradingOrchestrator()
    result = orchestrator.run_cycle(
        state=valid_state(), proposals=opposing, risk_request=risk_request(),
        execution_request=execution_request(), expected_edge_bps=20,
    )
    assert result.status is MasterCycleStatus.WAIT_FOR_CONFIRMATION
    assert result.execution is None
    orchestrator.close()


def test_quantity_cannot_exceed_authoritative_risk_result():
    orchestrator = MasterTradingOrchestrator()
    with pytest.raises(ValueError, match="exceeds"):
        orchestrator.run_cycle(
            state=valid_state(), proposals=proposals(), risk_request=risk_request(),
            execution_request=execution_request(quantity=100000), expected_edge_bps=20,
        )
    orchestrator.close()


def test_redteam_blocks_underfunded_liquidity_before_execution_simulation():
    orchestrator = MasterTradingOrchestrator()
    result = orchestrator.run_cycle(
        state=valid_state(), proposals=proposals(), risk_request=risk_request(),
        execution_request=execution_request(quantity=3, available=1), expected_edge_bps=20,
    )
    assert result.status is MasterCycleStatus.RED_TEAM_VETO
    assert result.execution is None
    assert result.virtual_order_id is None
    orchestrator.close()


def test_staging_requires_explicit_permission_and_manual_approval_account():
    core = CoreRuntime(settings=Settings(paper_trading_enabled=False))
    account = VirtualAccount("MASTER-STAGE-BLOCKED", 50_000, trading_mode=TradingMode.MANUAL_APPROVAL)
    orchestrator = MasterTradingOrchestrator(core=core)
    blocked = orchestrator.run_cycle(
        state=valid_state(), proposals=proposals(), risk_request=risk_request(),
        execution_request=execution_request(), expected_edge_bps=20,
        virtual_account=account, stage_virtual_order=True,
    )
    assert blocked.status is MasterCycleStatus.VIRTUAL_ORDER_STAGING_BLOCKED
    assert account.orders == {}
    core.close()


def test_opt_in_staging_creates_pending_approval_only_never_fills():
    core = CoreRuntime(settings=Settings(paper_trading_enabled=True))
    account = VirtualAccount("MASTER-STAGE-MANUAL", 50_000, trading_mode=TradingMode.MANUAL_APPROVAL)
    orchestrator = MasterTradingOrchestrator(core=core)
    result = orchestrator.run_cycle(
        state=valid_state(), proposals=proposals(), risk_request=risk_request(),
        execution_request=execution_request(), expected_edge_bps=20,
        virtual_account=account, stage_virtual_order=True,
    )
    assert result.status is MasterCycleStatus.VIRTUAL_ORDER_PENDING_APPROVAL
    order = account.orders[result.virtual_order_id]
    assert order.state.value == "PENDING_APPROVAL"
    assert order.filled_qty == 0
    assert result.order_submitted is False and result.live_trading_enabled is False
    core.close()


def test_digital_twin_preview_does_not_mutate_source_bars():
    orchestrator = MasterTradingOrchestrator()
    source = [{"open":100,"high":101,"low":99,"close":100,"volume":1000}]
    original = [dict(source[0])]
    stressed = orchestrator.stress_preview(source, StressScenario("test_shock", gap_pct=-1, intrabar_shock_pct=1))
    assert source == original
    assert stressed != source
    orchestrator.close()


def test_master_cycles_compete_for_same_strict_account_budget(tmp_path):
    core = CoreRuntime(settings=Settings(paper_trading_enabled=True))
    account = VirtualAccount("MASTER-STRICT", 50_000, state_dir=tmp_path,
                             strict_paper_mode=True, trading_mode=TradingMode.MANUAL_APPROVAL,
                             max_portfolio_exposure_pct=0.2, approval_authorizer=lambda *_: True)
    orchestrator = MasterTradingOrchestrator(core=core)
    def cycle(key=None):
        return orchestrator.run_cycle(
            state=valid_state(), proposals=proposals(), risk_request=risk_request(),
            execution_request=execution_request(), expected_edge_bps=20,
            virtual_account=account, stage_virtual_order=True, client_order_id=key,
        )
    try:
        first = cycle("session1")
        assert cycle("session1").virtual_order_id == first.virtual_order_id
        assert first.status is MasterCycleStatus.VIRTUAL_ORDER_PENDING_APPROVAL
        denied = cycle()
        assert denied.status is MasterCycleStatus.VIRTUAL_ORDER_STAGING_BLOCKED
        assert len(account.orders) == 1 and not denied.order_submitted
        assert "risk gate rejected" in denied.reasons[0]
        snap = account.dashboard_account_snapshot()
        assert snap["paper_commitments"]["pending_notional"] == 100
        assert snap["recent_orders"][0]["order_id"] == first.virtual_order_id
        account.cancel_order(first.virtual_order_id)
        assert cycle().status is MasterCycleStatus.VIRTUAL_ORDER_PENDING_APPROVAL
    finally:
        core.close()


def test_master_configured_roster_blocks_missing_specialist_before_risk():
    from nexus_titan.intelligence.pipeline import TradingIntelligencePipeline
    orchestrator = MasterTradingOrchestrator(
        pipeline=TradingIntelligencePipeline(expected_roles=("TREND", "MOMENTUM", "VOLATILITY")))
    try:
        result = orchestrator.run_cycle(
            state=valid_state(), proposals=proposals(), risk_request=risk_request(),
            execution_request=execution_request(), expected_edge_bps=20)
        assert result.status is MasterCycleStatus.WAIT_FOR_CONFIRMATION
        assert result.pipeline.risk_approved is None and result.execution is None
        assert result.virtual_order_id is None and not result.order_submitted
    finally:
        orchestrator.close()


def test_master_complete_configured_roster_still_requires_risk_and_redteam():
    from nexus_titan.intelligence.pipeline import TradingIntelligencePipeline
    orchestrator = MasterTradingOrchestrator(
        pipeline=TradingIntelligencePipeline(expected_roles=("TREND", "MOMENTUM")))
    try:
        missing_risk = orchestrator.run_cycle(
            state=valid_state(), proposals=proposals(), risk_request=None,
            execution_request=execution_request(), expected_edge_bps=20)
        assert missing_risk.status is MasterCycleStatus.RISK_CHECK_REQUIRED
        assert missing_risk.execution is None
        rejected = orchestrator.run_cycle(
            state=valid_state(), proposals=proposals(), risk_request=risk_request(),
            execution_request=ExecutionRequest("BUY", 1, 100, 10, spread_bps=50, slippage_bps=50),
            expected_edge_bps=10)
        assert rejected.status is MasterCycleStatus.RED_TEAM_VETO
        assert rejected.execution is None and not rejected.order_submitted
    finally:
        orchestrator.close()


@pytest.mark.parametrize("strict", [False, True])
def test_production_never_stages_into_legacy_account(tmp_path, strict):
    core = CoreRuntime(settings=Settings(environment="production", paper_trading_enabled=True))
    account = VirtualAccount("PRODUCTION-NO-GO", 50_000, state_dir=tmp_path,
                             strict_paper_mode=strict, trading_mode=TradingMode.MANUAL_APPROVAL,
                             approval_authorizer=lambda *_: True)
    orchestrator = MasterTradingOrchestrator(core=core)
    args = dict(state=valid_state(), proposals=proposals(), risk_request=risk_request(),
                execution_request=execution_request(), expected_edge_bps=20)
    try:
        before = account.dashboard_account_snapshot()
        result = orchestrator.run_cycle(**args, virtual_account=account, stage_virtual_order=True)
        assert result.status is MasterCycleStatus.VIRTUAL_ORDER_STAGING_BLOCKED
        assert "GLOBAL_PAPER_CUTOVER_NOT_VERIFIED" in result.reasons[0]
        assert not result.order_submitted and not result.live_trading_enabled
        assert account.orders == {}
        assert account.dashboard_account_snapshot() == before
        assert orchestrator.run_cycle(**args).status is MasterCycleStatus.SHADOW_FILL_SIMULATED
    finally:
        core.close()


@pytest.mark.parametrize("defect", ["expired", "future", "naive", "reversed"])
def test_legacy_staging_rechecks_state_age_at_mutation_boundary(defect):
    core = CoreRuntime(settings=Settings(paper_trading_enabled=True))
    account = VirtualAccount("STATE-TIME-REVIEW", 50_000, trading_mode=TradingMode.MANUAL_APPROVAL)
    state = valid_state()
    if defect == "expired":
        state = replace(state, event_time=state.event_time-timedelta(minutes=3),
                        ingest_time=state.ingest_time-timedelta(minutes=3))
    elif defect == "future":
        state = replace(state, event_time=state.event_time+timedelta(minutes=3),
                        ingest_time=state.ingest_time+timedelta(minutes=3))
    elif defect == "naive":
        state = replace(state, event_time=state.event_time.replace(tzinfo=None))
    else:
        state = replace(state, ingest_time=state.event_time-timedelta(seconds=1))
    args = dict(state=state, proposals=proposals(), risk_request=risk_request(),
                execution_request=execution_request(), expected_edge_bps=20)
    try:
        orchestrator = MasterTradingOrchestrator(core=core)
        result = orchestrator.run_cycle(**args, virtual_account=account, stage_virtual_order=True)
        assert result.status is MasterCycleStatus.VIRTUAL_ORDER_STAGING_BLOCKED
        assert "freshness" in result.reasons[0]
        assert account.orders == {}
        # Only well-ordered, aware historical snapshots may reach simulation.
        replay = orchestrator.run_cycle(**args)
        if defect in ("naive", "reversed"):
            assert replay.status is MasterCycleStatus.DATA_INVALID
            assert replay.execution is result.execution is None
            assert replay.red_team is result.red_team is None
            assert not replay.order_submitted and not result.order_submitted
        else:
            assert replay.status is MasterCycleStatus.SHADOW_FILL_SIMULATED
        assert not account.orders
    finally:
        core.close()


def test_environment_loaded_default_master_denies_staging_but_preserves_shadow(monkeypatch):
    monkeypatch.setenv('TITAN_ENVIRONMENT', 'production')
    monkeypatch.setenv('TITAN_PAPER_TRADING_ENABLED', 'true')
    account = VirtualAccount('ENV-MASTER', 50_000, trading_mode=TradingMode.MANUAL_APPROVAL)
    orchestrator = MasterTradingOrchestrator()
    try:
        args = dict(state=valid_state(), proposals=proposals(), risk_request=risk_request(),
                    execution_request=execution_request(), expected_edge_bps=20)
        result = orchestrator.run_cycle(**args, virtual_account=account, stage_virtual_order=True)
        assert result.status is MasterCycleStatus.VIRTUAL_ORDER_STAGING_BLOCKED
        assert result.reasons == ('GLOBAL_PAPER_CUTOVER_NOT_VERIFIED',)
        assert account.orders == {}
        assert orchestrator.run_cycle(**args).status is MasterCycleStatus.SHADOW_FILL_SIMULATED
    finally:
        orchestrator.close()


def _bound_lanes(state):
    from nexus_titan.intelligence.evidence_integrity import EvidenceEnvelope
    from nexus_titan.intelligence.specialist_roles import SPECIALIST_ROLES
    lanes = []
    for role in SPECIALIST_ROLES:
        metadata = dict(source_id='feed-'+role, evidence_id='record-'+role,
                        observed_at=state.ingest_time.isoformat())
        payload = dict(**metadata, role=role, action='BUY', reason='synthetic',
                       invalidation='changed path', interval=state.interval,
                       event_time=state.event_time.isoformat(), symbol=state.symbol, exchange=state.exchange)
        lanes.append(EvidenceEnvelope.build(**metadata, payload=payload))
    return lanes


@pytest.mark.parametrize("fault", ["source_alias", "id_alias", "late", "other_symbol",
                                   "missing_role", "relabel", "conflict", "hold", "risk", "valid"])
def test_bound_specialist_batch_at_paper_boundary(fault):
    from nexus_titan.intelligence.evidence_integrity import EvidenceEnvelope
    state = valid_state()
    lanes = _bound_lanes(state)
    payload = lanes[-1].payload.copy()
    if fault == 'source_alias':
        payload['source_id'] = lanes[0].source_id.lower().replace('feed', 'ｆｅｅｄ')
    if fault == 'id_alias':
        payload['evidence_id'] = lanes[0].evidence_id.lower()
    if fault == 'late':
        payload['observed_at'] = (state.ingest_time+timedelta(seconds=1)).isoformat()
    if fault == 'other_symbol':
        payload['symbol'] = 'BANKNIFTY'
    if fault in ('conflict', 'hold'):
        payload['action'] = 'SELL' if fault == 'conflict' else 'HOLD'
    lanes[-1] = EvidenceEnvelope.build(payload=payload, **{
        k: payload[k] for k in ('source_id', 'evidence_id', 'observed_at')})
    if fault == 'missing_role':
        lanes.pop()
    if fault == 'relabel':
        lanes[-1] = replace(lanes[-1], source_id='new-feed')
    account = VirtualAccount("BOUND", 50000, trading_mode=TradingMode.MANUAL_APPROVAL)
    core = CoreRuntime(settings=Settings(paper_trading_enabled=True))
    orchestrator = MasterTradingOrchestrator(core=core)
    args = dict(state=state, evidence_envelopes=lanes, risk_request=risk_request(),
                execution_request=execution_request(), expected_edge_bps=20,
                virtual_account=account, stage_virtual_order=True)
    try:
        if fault in ('conflict', 'hold', 'risk', 'valid'):
            if fault == 'risk':
                args['risk_request'] = replace(risk_request(), side='SELL')
            result = orchestrator.run_cycle_from_verified_evidence(**args)
            if fault == 'valid':
                assert result.status is MasterCycleStatus.VIRTUAL_ORDER_PENDING_APPROVAL
                assert len(account.orders) == 1 and not account.positions
                return
            assert result.status is (MasterCycleStatus.RISK_REJECTED if fault == 'risk'
                                     else MasterCycleStatus.WAIT_FOR_CONFIRMATION)
            assert result.execution is None
        else:
            with pytest.raises(ValueError, match='independent source|duplicate evidence|decision time|scope|eight'):
                orchestrator.run_cycle_from_verified_evidence(**args)
        assert not account.orders and not account.positions
    finally:
        core.close()
