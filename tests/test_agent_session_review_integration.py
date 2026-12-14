"""Exact repository integration; not a substitute for independent market acceptance."""
import csv
from datetime import datetime, timedelta
import hashlib
import json
import sys

from scripts.run_agent_evaluation_v2 import synthetic
from scripts.run_agent_session_review import main
from nexus_titan.self_improvement.engine import LearningRecord, LearningStore, _skill_digest, _skill_json


def test_real_replay_cli(tmp_path, monkeypatch):
    data = tmp_path/'market.csv'
    rows = []
    for day in range(8):
        for bar in synthetic(6281+day, 'UP' if day%2==0 else 'DOWN'):
            rows.append(bar | {'timestamp': (datetime.fromisoformat(bar['timestamp'])+timedelta(days=day)).isoformat()})
    with data.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    output = tmp_path/'review.json'
    monkeypatch.setattr(sys, 'argv', ['review', '--csv', str(data), '--output', str(output)])
    assert main()==0
    report=json.loads(output.read_text())
    assert report['source_sha256']==hashlib.sha256(data.read_bytes()).hexdigest()
    review=report['session_review']
    assert review['evaluated_sessions']==3 and review['opportunities']>0
    assert review['source']=='USER_SUPPLIED_UNVERIFIED' and review['operational_acceptance'] is False


def test_real_evolve_readonly_cli(tmp_path, monkeypatch):
    path=tmp_path/'learning.sqlite'
    store=LearningStore(path)
    body={'synthetic':True,'probe':'session-review'}
    record=LearningRecord('synthetic-session-review','fo-synthetic-closed-order-v1',_skill_json(body),
                          _skill_digest(body),'2026-01-01T00:00:00+00:00',0.,'synthetic test',('research-only','no-promotion'))
    trial=dict(title='Stress execution',hypothesis='Costs erase profit',metric='synthetic_net_paise',samples=1,
               before=10,after=-20,reasons=['NON_POSITIVE_STRESSED_NET'])
    added,ids=store.checkpoint_closed_trials([record],[trial])
    assert added==1
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    output=tmp_path/'priority.json'
    monkeypatch.setattr(sys,'argv',['review','--learning-db',str(path),'--trial',ids[0],'--output',str(output)])
    assert main()==0
    report=json.loads(output.read_text())['diagnostics']
    assert report['priorities'][0]['reason']=='NON_POSITIVE_STRESSED_NET'
    assert report['independent_evidence_count']==0 and not report['strategy_promotion_authorized']
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before
