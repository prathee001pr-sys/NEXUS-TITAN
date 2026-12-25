"""Malformed rehashed receipts must not pass lineage checks."""
import json
import pytest
from test_omega_decision_alternatives import inputs
from nexus_titan.self_improvement.decision_alternatives import review_decision_alternatives, decision_source_lineage
from nexus_titan.self_improvement.decision_memory import decision_review_lineage
from nexus_titan.self_improvement.engine import LearningStore
from nexus_titan.self_improvement.research_campaign import _digest, _json

@pytest.mark.parametrize('field,value', [('net_pnl', True), ('fees', -1), ('closed_trades', 2), ('intrabar_stops', 2), ('risk_rejections', -1), ('trade_log_sha256', 'bogus'), ('return_pct', 999), ('status', 'ABSTAINED'), ('net_pnl_minus_abstention', 999), ('max_drawdown_pct', -1), ('unexpected', 'x')])
def test_rehashed_malformed_score_blocks_both_views(tmp_path, field, value):
    store = LearningStore(tmp_path/'memory.db')
    bars, settings = inputs()
    receipt = review_decision_alternatives(store, bars, **settings)
    record = store.get_learning(receipt['record_id'])
    body = json.loads(record.content)
    body['alternatives']['LONG'][field] = value
    source = json.loads(store.get_learning(receipt['source_id']).content)
    source['review_sha256'] = _digest(body)
    new_id = 'fo-decision-source:' + _digest(source)
    with store._connect() as db:
        db.execute('UPDATE learnings SET content=?,source=? WHERE learning_id=?', (_json(body),_digest(body),record.learning_id))
        db.execute('UPDATE learnings SET learning_id=?,content=?,source=? WHERE learning_id=?', (new_id,_json(source),_digest(source),receipt['source_id']))
    with pytest.raises(ValueError):
        decision_review_lineage(store, record.learning_id)
    with pytest.raises(ValueError):
        decision_source_lineage(store, new_id)

@pytest.mark.parametrize('tags', ['{"research-only":1,"NIFTY-TEST":2}', 'null', '42', '[1]'])
def test_invalid_tags_fail_closed(tmp_path, tags):
    store = LearningStore(tmp_path/'memory.db')
    bars, settings = inputs()
    receipt = review_decision_alternatives(store, bars, **settings)
    with store._connect() as db:
        db.execute('UPDATE learnings SET tags_json=? WHERE learning_id=?', (tags,receipt['record_id']))
    with pytest.raises(ValueError):
        decision_review_lineage(store, receipt['record_id'])
    with pytest.raises(ValueError):
        decision_source_lineage(store, receipt['source_id'])
