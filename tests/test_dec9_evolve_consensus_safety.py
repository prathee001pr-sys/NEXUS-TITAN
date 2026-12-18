"""Fail-closed agent coordination and typed offline EVOLVE evidence."""
from dataclasses import replace
from decimal import Decimal
import pytest
from test_signal_consensus import state, proposal
from test_stage211_215_batch import all_valid
from nexus_titan.intelligence.consensus import ConsensusEngine, Decision
from nexus_titan.data.stage213_evolve_holdout import audit_evolve_holdout
from nexus_titan.data.stage215_evolve_no_go_gate import evaluate_evolve_safety_no_go


@pytest.mark.parametrize('alias', ['Ｔ０２', 'T０2', 'Ｔ02', 'T02\u200b', 'T02\n', 'T02\t', 'T02\u202e'])
def test_role_alias_or_hidden_control_cannot_supply_second_vote(alias):
    result = ConsensusEngine().evaluate(state(), [proposal('T02', 'BUY'), proposal(alias, 'BUY')])
    assert result.decision is Decision.WAIT_FOR_CONFIRMATION and result.action is None


@pytest.mark.parametrize('alias', ['ｅvidence:T02', 'evidence:Ｔ０２', 'evidence:T02\u200b', 'evidence:T02\n'])
def test_evidence_alias_or_hidden_control_cannot_supply_second_vote(alias):
    result = ConsensusEngine().evaluate(state(), [proposal('T02', 'BUY'), replace(proposal('T05', 'BUY'), evidence_ref=alias)])
    assert result.decision is Decision.WAIT_FOR_CONFIRMATION and result.action is None


@pytest.mark.parametrize('error', [KeyError, IndexError, ArithmeticError, Exception])
def test_interrupted_specialist_stream_fails_closed(error):
    def stream():
        yield proposal('T02', 'BUY')
        yield proposal('T05', 'BUY')
        raise error('private detail')
    result = ConsensusEngine().evaluate(state(), stream())
    assert result.decision is Decision.WAIT_FOR_CONFIRMATION and result.action is None
    assert 'private detail' not in repr(result)


@pytest.mark.parametrize('field,value', [('regime', {}), ('context', None), ('options_flow', []), ('provenance', {'source_id': 1}), ('provenance', {'source_id': ' '}), ('price_volume', {'open': 1}), ('symbol', None), ('interval', '')])
def test_forged_quality_label_cannot_hide_invalid_snapshot(field, value):
    result = ConsensusEngine().evaluate(replace(state(), **{field:value}), [proposal('T02','BUY'), proposal('T05','BUY')])
    assert result.decision is Decision.DATA_INVALID and result.action is None


@pytest.mark.parametrize('changes', [{'close':float('nan')}, {'low':999}, {'volume':-1}, {'high':True}])
def test_modified_price_block_rechecked(changes):
    s=state()
    result=ConsensusEngine().evaluate(replace(s, price_volume=dict(s.price_volume, **changes)), [proposal('T02','BUY'), proposal('T05','BUY')])
    assert result.decision is Decision.DATA_INVALID



@pytest.mark.parametrize('field,value', [('holdout_net_pnl', Decimal('sNaN')), ('holdout_net_pnl', Decimal('NaN')), ('holdout_net_pnl', Decimal('Infinity')), ('holdout_net_pnl',30), ('train_count',2.0), ('holdout_count',2.0), ('blockers',None), ('blockers',[])])
def test_typed_holdout_receipt_rejects_corruption_without_exception(field,value):
    args=all_valid()
    args['holdout']=replace(args['holdout'],**{field:value})
    receipt=evaluate_evolve_safety_no_go(**args)
    assert not receipt.eligible_for_internal_offline_research_review and not receipt.evidence_sha256


@pytest.mark.parametrize('component', ['candidate_receipt','review_receipt','veto','execution'])
@pytest.mark.parametrize('bad', [None, [], '', False])
def test_invalid_empty_blocker_type_does_not_grant_review(component,bad):
    args=all_valid()
    args[component]=replace(args[component],blockers=bad)
    receipt=evaluate_evolve_safety_no_go(**args)
    assert not receipt.eligible_for_internal_offline_research_review and not receipt.evidence_sha256
    if component in ('candidate_receipt','review_receipt'):
        holdout=audit_evolve_holdout(args['observations'],candidate=args['candidate_receipt'],review=args['review_receipt'])
        assert not holdout.eligible_for_offline_research
