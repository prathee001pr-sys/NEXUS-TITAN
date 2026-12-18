"""Bounded operator prioritization and archive-preserving review rejection."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from nexus_titan.self_improvement.agents import EvolutionAgentCoordinator
from nexus_titan.self_improvement.engine import LearningStore, TitanEvolveEngine

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/run_evolve_agents.py'


def event(store, agent, status, duration=1):
    store.audit('EVOLVE_AGENT_RUN', 'agent', agent,
                {'status': status, 'duration_ms': duration, 'summary': 'fixture'})


def test_priority_preserves_severity_roster_and_evidence(tmp_path):
    store = LearningStore(tmp_path/'audit.db')
    for agent in ('DEEP_RESEARCH', 'QUALITY_ASSURANCE', 'ADVERSARIAL_RED_TEAM'):
        event(store, agent, 'ERROR')
    event(store, 'LEARNING_MEMORY', 'COMPLETED', True)
    for _ in range(3):
        event(store, 'SELF_ANALYSIS', 'ERROR')
    coordinator = EvolutionAgentCoordinator(TitanEvolveEngine(LearningStore(store.db_path, read_only=True)), llm_enabled=False)
    roster = coordinator.agent_ids
    health = coordinator.health_report()
    request = {'operation':'research_priority','limit':3}
    envelope = coordinator.run_improvement_review(request)
    report = envelope['result']
    assert [t['agent_id'] for t in report['selected_tasks']] == ['LEARNING_MEMORY', 'SELF_ANALYSIS', 'ADVERSARIAL_RED_TEAM']
    assert [t['agent_id'] for t in report['deferred_tasks'][:2]] == ['QUALITY_ASSURANCE','DEEP_RESEARCH']
    tasks = report['selected_tasks'] + report['deferred_tasks']
    assert report['total_tasks'] == len(tasks) == len(health['research_review_backlog'])
    assert all(t['audit_window_sha256'] == health['agents'][t['agent_id']]['audit_window_sha256'] for t in tasks)
    assert report['specialist_roster'] == list(roster) and coordinator.agent_ids == roster
    assert coordinator.run_improvement_review(request) == envelope
    assert envelope['provider_requests'] == 0 and not envelope['agent_cycle_executed']
    assert not report['paper_order_authorized'] and not report['automatic_agent_mutation_authorized']
    assert not store.list_learnings()
    assert coordinator.health_report() == health


@pytest.mark.parametrize('request_body', [
    {'operation':'checkpoint','window':True}, {'operation':'checkpoint','window':101},
    {'operation':'checkpoint','promote_skill':True}, {'operation':'evaluate','learning_id':'invalid'},
    {'operation':'evaluate','learning_id':'specialist-review:'+'0'*64,'extra':1},
    {'operation':'research_priority','limit':0}, {'operation':'research_priority','limit':True},
    {'operation':'research_priority','limit':25}, {'operation':'research_priority','agents':['DEEP_RESEARCH']},
])
def test_invalid_requests_rejected_before_writable_open(tmp_path, request_body):
    db = tmp_path/'absent'/'audit.db'
    plan = tmp_path/'plan.json'
    plan.write_text(json.dumps(request_body))
    result = subprocess.run([sys.executable,str(SCRIPT),'--db',str(db),'--review-plan',str(plan)],
                            capture_output=True,text=True,timeout=30)
    assert result.returncode == 2 and not db.parent.exists()


@pytest.mark.parametrize('initial', [None,b'',b'bad sqlite archive'])
def test_checkpoint_does_not_provision_or_modify_archive(tmp_path, initial):
    db = tmp_path/'audit.db'
    if initial is not None:
        db.write_bytes(initial)
    plan = tmp_path/'plan.json'
    plan.write_text('{"operation":"checkpoint"}')
    result = subprocess.run([sys.executable,str(SCRIPT),'--db',str(db),'--review-plan',str(plan)],
                            capture_output=True,text=True,timeout=30)
    assert result.returncode == 2
    assert (db.read_bytes() if db.exists() else None) == initial


def test_priority_cli_is_read_only(tmp_path):
    db = tmp_path/'audit.db'
    store = LearningStore(db)
    event(store,'DEEP_RESEARCH','ERROR')
    plan = tmp_path/'plan.json'
    plan.write_text('{"operation":"research_priority","limit":1}')
    result = subprocess.run([sys.executable,str(SCRIPT),'--db',str(db),'--review-plan',str(plan)],
                            capture_output=True,text=True,timeout=30)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['result']['selected_tasks'][0]['agent_id'] == 'DEEP_RESEARCH'
    assert report['result']['deferred_tasks'] and not store.list_learnings()
