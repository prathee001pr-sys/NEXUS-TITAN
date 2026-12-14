"""These integration tests activate only on the exact Stage95 full repository."""
import runpy
from pathlib import Path
import pytest
from nexus_titan.operations.stage96_accounting_review import selected_fo_scorecard

ROOT=Path(__file__).resolve().parents[1]
STAGE95=ROOT/'tests'/'test_stage95_fo_closed_trade_pipeline.py'

@pytest.mark.skipif(not STAGE95.is_file(),reason='Exact Stage95 checkout required; not in standalone candidate')
def test_actual_stage95_closed_trade_pipeline_and_accounting(tmp_path):
    h=runpy.run_path(str(STAGE95))
    env,pipeline=h['setup'](tmp_path)
    op,_=h['open_order'](env,pipeline)
    h['fill_order'](env,pipeline,op)
    h['fill_order'](env,pipeline,op,fill_id='fill-2')
    h['close_order'](env,pipeline,op.order_id)
    h['close_order'](env,pipeline,op.order_id,operation_id='close-2')
    r=selected_fo_scorecard(pipeline)
    assert r['market']=='INDIAN_FO' and r['currency']=='INR'
    assert r['journal_revision']>=3
    assert r['realized_net_pnl_cents']==pipeline.dashboard()['performance']['realized_net_pnl_cents']
    assert r['position_count']==0 and r['closed_position_count']==1
    assert not r['live_trading_enabled'] and not r['real_market_shadow_validated']

@pytest.mark.skipif(not STAGE95.is_file(),reason='Exact Stage95 checkout required; not in standalone candidate')
def test_actual_stage95_open_without_market_evidence_has_no_equity(tmp_path):
    h=runpy.run_path(str(STAGE95))
    env,pipeline=h['setup'](tmp_path)
    op,_=h['open_order'](env,pipeline)
    h['fill_order'](env,pipeline,op)
    r=selected_fo_scorecard(pipeline)
    assert r['position_count']==1
    assert r['synthetic_equity_cents'] is None
    assert r['profit_factor'] is None


def test_partial_fill_and_pending_reservation_must_match_read_model_and_memory(tmp_path, monkeypatch):
    from dataclasses import replace
    from nexus_titan.operations.stage96_accounting_review import FOAccountingBlocked, reconcile_fo_snapshot
    from nexus_titan.operations.paper_controls import PaperOperationBlocked
    from nexus_titan.self_improvement import LearningStore

    h = runpy.run_path(str(STAGE95))
    env, pipeline = h['setup'](tmp_path)
    op, _ = h['open_order'](env, pipeline)
    h['fill_order'](env, pipeline, op)
    snapshot = pipeline.gateway.snapshot()
    assert snapshot.reserved_cents > 0
    assert reconcile_fo_snapshot(snapshot).position_count == 1
    order, = snapshot.orders
    store = LearningStore(tmp_path / 'review.sqlite')
    for altered in (
        replace(snapshot, available_cents=snapshot.available_cents + 1),
        replace(snapshot, reserved_cents=snapshot.reserved_cents - 1,
                available_cents=snapshot.available_cents + 1),
        replace(snapshot, orders=(replace(order, closed_quantity=1),)),
        replace(snapshot, orders=(replace(order, paid_fees_cents=order.paid_fees_cents + 1),)),
        replace(snapshot, orders=(replace(order, exit_proceeds_cents=1),)),
        replace(snapshot, entry_fees_cents=True),
    ):
        monkeypatch.setattr(pipeline.gateway, 'snapshot', lambda: altered)
        with pytest.raises(PaperOperationBlocked):
            pipeline.dashboard()
        with pytest.raises(FOAccountingBlocked):
            pipeline.record_closed_experience(store)
    assert store.list_learnings() == []


@pytest.mark.parametrize('market,bid', [('NIFTY', 605), ('BANKNIFTY', 550)])
def test_closed_experience_reconciles_fee_drag_and_cannot_promote(tmp_path, market, bid):
    from nexus_titan.self_improvement import LearningStore, TitanEvolveEngine
    from nexus_titan.self_improvement.agents import EvolutionAgentContext, LearningMemoryAgent

    h = runpy.run_path(str(STAGE95))
    env, pipeline = h['setup'](tmp_path, underlying=market)
    op, _ = h['open_order'](env, pipeline, market)
    h['fill_order'](env, pipeline, op)
    h['fill_order'](env, pipeline, op, fill_id='second')
    h['close_order'](env, pipeline, op.order_id, bid=bid)
    db = tmp_path / 'learning.sqlite'
    assert pipeline.record_closed_experience(LearningStore(db))['closed_by_underlying'] == {}
    h['close_order'](env, pipeline, op.order_id, operation_id='final', bid=bid)
    store = LearningStore(db)
    receipt = pipeline.record_closed_experience(store)
    assert set(receipt['closed_by_underlying']) == {market}
    row = receipt['closed_by_underlying'][market]
    journal = pipeline.dashboard()['account']
    assert row['gross_paise'] - row['fees_paise'] == row['net_paise']
    assert row['net_paise'] == journal['cash_cents'] - journal['initial_cents']
    if market == 'BANKNIFTY':
        assert row['gross_paise'] == 0 and row['net_paise'] == -row['fees_paise'] < 0
        assert row['fee_reversals'] == 0
        assert row['review_reasons'] == ['NEGATIVE_NET_RESULT']
    else:
        assert row['net_wins'] == 1 and not row['review_reasons']
    assert row['net_wins'] + row['net_losses'] == row['closed_orders'] == 1
    assert receipt['independent_evidence_count'] == 0
    assert pipeline.record_closed_experience(LearningStore(db)) == dict(receipt, added=0)
    engine = TitanEvolveEngine(store)
    trial_id, = receipt['trial_ids']
    review = LearningStore(db, read_only=True).diagnostic_trial_review(trial_id)
    assert review['result'] == ('REJECT' if market == 'BANKNIFTY' else 'REVIEW')
    assert review['trial']['samples'] == 1
    assert review['trial']['before'] == row['net_paise']
    assert review['trial']['after'] == row['net_paise'] - 2 * 50 * review['trial']['tick_paise']
    assert review['learning_id'] == receipt['learning_ids'][0]
    assert not review['independent_test_verified'] and review['independent_evidence_count'] == 0
    with pytest.raises(PermissionError, match='Diagnostic'):
        engine.record_experiment(trial_id, 0, 2, 'accuracy', 50, True, True)
    with pytest.raises(PermissionError, match='Diagnostic'):
        engine.approve_and_promote_skill(trial_id, 'test', 'test', 'test', 'operator')
    context = EvolutionAgentContext(engine, {'memory_query': 'fo-synthetic-closed-order-v1'})
    assert LearningMemoryAgent().run(context).artifacts['retrieved_ids'] == receipt['learning_ids']
    assert context.shared['memory_references'] == []
    with pytest.raises(ValueError, match='Diagnostic'):
        engine.propose_skill_draft('draft', 'review', 'check', 'reason', receipt['learning_ids'])


def test_fee_stress_exceeding_existing_reservation_is_vetoed(tmp_path):
    from dataclasses import replace
    from nexus_titan.operations.isolated_atomic_execution_book import Stage55SyntheticBookBlocked
    h = runpy.run_path(str(STAGE95))
    env, pipeline = h['setup'](tmp_path, underlying='BANKNIFTY')
    pipeline.costs = replace(pipeline.costs, option_brokerage_flat=.50)
    op, _ = h['open_order'](env, pipeline, 'BANKNIFTY')
    before = pipeline.gateway.snapshot()
    with pytest.raises(Stage55SyntheticBookBlocked, match='remaining limits'):
        h['fill_order'](env, pipeline, op)
    assert pipeline.gateway.snapshot() == before
