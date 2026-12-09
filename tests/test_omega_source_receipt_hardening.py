"""Fail-closed checks for locally rehashed but invalid source receipts."""
from dataclasses import replace
import json
import sqlite3

import pytest

from nexus_titan.self_improvement.decision_alternatives import decision_source_lineage, review_decision_alternatives
from nexus_titan.self_improvement.engine import LearningStore
from nexus_titan.self_improvement.research_campaign import _digest, _json
from test_omega_decision_alternatives import inputs


@pytest.mark.parametrize('field,value', [
    ('data_sha256', 'unverified'), ('decision_index', True), ('decision_index', -1),
    ('decision_index', 1997), ('declared_dataset_class', 'AUTHENTICATED'),
    ('review_id', 'not-an-id'), ('extra_authority', True), ('window_sha256', 'f'*64),
])
def test_rehashed_invalid_source_rejected(tmp_path, field, value):
    store = LearningStore(tmp_path/'memory.db')
    bars, settings = inputs()
    receipt = review_decision_alternatives(store, bars, **settings)
    record = store.get_learning(receipt['source_id'])
    body = json.loads(record.content)
    body[field] = value
    identity = 'fo-decision-source:' + _digest(body)
    store.add_learnings_once([replace(record, learning_id=identity, content=_json(body), source=_digest(body))])
    with pytest.raises(ValueError):
        decision_source_lineage(store, identity)
    assert decision_source_lineage(store, receipt['source_id'])['independent_evidence_count'] == 0


@pytest.mark.parametrize('target', ['source_id', 'record_id'])
def test_changed_tags_rejected(tmp_path, target):
    db = tmp_path/'memory.db'
    store = LearningStore(db)
    bars, settings = inputs()
    receipt = review_decision_alternatives(store, bars, **settings)
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE learnings SET tags_json=? WHERE learning_id=?', ('[]', receipt[target]))
    with pytest.raises(ValueError):
        decision_source_lineage(LearningStore(db, read_only=True), receipt['source_id'])


@pytest.mark.parametrize('mutation', ['schema', 'contract', 'alternatives', 'timestamp'])
def test_rehashed_invalid_review_rejected_through_source(tmp_path, mutation):
    store = LearningStore(tmp_path/'memory.db')
    bars, settings = inputs()
    receipt = review_decision_alternatives(store, bars, **settings)
    review_record = store.get_learning(receipt['record_id'])
    source_record = store.get_learning(receipt['source_id'])
    review = json.loads(review_record.content)
    if mutation == 'schema':
        review['scope']['schema'] = 'unknown'
    elif mutation == 'contract':
        review['scope']['options']['instrument_symbol'] = 'OTHER'
    elif mutation == 'alternatives':
        review['alternatives'].pop('ABSTAIN')
    else:
        review['scope']['horizon_end_timestamp'] = review['scope']['decision_timestamp']
    identity = 'fo-decision-review:' + _digest(review['scope'])
    # The alternatives-only mutation retains the original scope ID; use a new valid
    # scope pin so the fixture does not overwrite the genuine archived review.
    if identity == receipt['record_id']:
        review['scope']['evaluator_sha256'] = 'a'*64
        identity = 'fo-decision-review:' + _digest(review['scope'])
    store.add_learnings_once([replace(review_record, learning_id=identity, content=_json(review), source=_digest(review))])
    source = json.loads(source_record.content)
    source.update(review_id=identity, review_sha256=_digest(review))
    source_id = 'fo-decision-source:' + _digest(source)
    store.add_learnings_once([replace(source_record, learning_id=source_id, content=_json(source), source=_digest(source))])
    with pytest.raises(ValueError):
        decision_source_lineage(store, source_id)
    assert decision_source_lineage(store, receipt['source_id'])['record_id'] == receipt['record_id']
