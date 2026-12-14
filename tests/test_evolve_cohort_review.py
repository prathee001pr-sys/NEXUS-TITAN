import pytest
from scripts.run_evolve_cohort_review import cohort_priorities


def ids(prefix,letters):
    return [prefix+':'+c*64 for c in letters]


class Store:
    def __init__(self):
        self.trials=ids('diagnostic-trial','abcd')
        self.learning=ids('agent-evaluation','abc')+['closed-trade']
        self.sources={k:dict(schema='titan.evolve.agent-evaluation.v1',source='SYNTHETIC',
                             cohort_sha256=c*64,independent_evidence_count=0,
                             strategy_promotion_authorized=False,weight_change_authorized=False,
                             human_review_required=True) for k,c in zip(self.learning,'aab')}
        self.rows={t:dict(learning_id=l,trial={'reasons':['COST']},independent_evidence_count=0,
                          human_review_required=True,strategy_promotion_authorized=False,
                          weight_change_authorized=False) for t,l in zip(self.trials,self.learning)}
    def diagnostic_trial_review(self,identity):return self.rows[identity]
    def agent_evaluation_review(self,identity):return self.sources[identity]


def test_duplicate_cohort_cannot_masquerade_as_recurrence():
    s=Store(); r=cohort_priorities(s,s.trials[:2])['priorities'][0]
    assert len(r['learning_ids'])==2 and r['distinct_known_cohorts']==1
    assert r['repeated_known_records']==1 and not r['recurring_across_known_cohorts']
    assert r['next_action']=='COLLECT_SEPARATE_EVIDENCE'


def test_distinct_cohorts_and_unknown_records():
    s=Store(); report=cohort_priorities(s,s.trials);r=report['priorities'][0]
    assert r['distinct_known_cohorts']==2 and r['recurring_across_known_cohorts']
    assert r['unknown_cohort_records']==['closed-trade']
    assert report['independent_evidence_count']==0 and not report['strategy_promotion_authorized']
    assert report==cohort_priorities(s,list(reversed(s.trials)))


@pytest.mark.parametrize('field,value',[('cohort_sha256','invalid'),('source','AUTHENTICATED'),
    ('independent_evidence_count',True),('strategy_promotion_authorized',True),
    ('weight_change_authorized',True),('human_review_required',False)])
def test_reject_untrusted_cohort_metadata(field,value):
    s=Store();s.sources[s.learning[0]][field]=value
    with pytest.raises(ValueError):cohort_priorities(s,s.trials)
