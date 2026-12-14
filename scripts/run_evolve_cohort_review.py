"""Read-only EVOLVE diagnostic triage that distinguishes records from cohorts."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(root / "src"), str(root)]

from scripts.run_agent_session_review import diagnostic_priorities


def cohort_priorities(store, identities):
    """Reuse verified diagnostic lineage; repeated records are not new cohorts.

    Closed-order diagnoses do not carry a comparable evaluation-cohort identity
    and are deliberately left unclassified. No count proves independence.
    """
    report = diagnostic_priorities(store, identities)
    cohort_by_learning = {}
    for row in report['priorities']:
        for identity in row['learning_ids']:
            if identity in cohort_by_learning:
                continue
            if not re.fullmatch(r'agent-evaluation:[0-9a-f]{64}', identity):
                cohort_by_learning[identity] = None
                continue
            source = store.agent_evaluation_review(identity)
            cohort = source.get('cohort_sha256')
            if (source.get('schema') != 'titan.evolve.agent-evaluation.v1'
                    or source.get('source') not in ('SYNTHETIC','USER_SUPPLIED_UNVERIFIED')
                    or not isinstance(cohort,str) or not re.fullmatch(r'[0-9a-f]{64}',cohort)
                    or type(source.get('independent_evidence_count')) is not int
                    or source['independent_evidence_count'] != 0
                    or source.get('strategy_promotion_authorized') is not False
                    or source.get('weight_change_authorized') is not False
                    or source.get('human_review_required') is not True):
                raise ValueError('Invalid diagnostic cohort evidence')
            cohort_by_learning[identity] = cohort
        known = {cohort_by_learning[i] for i in row['learning_ids']} - {None}
        unknown = [i for i in row['learning_ids'] if cohort_by_learning[i] is None]
        row.update(cohort_ids=sorted(known), distinct_known_cohorts=len(known),
                   repeated_known_records=len(row['learning_ids'])-len(unknown)-len(known),
                   unknown_cohort_records=unknown, recurring_across_known_cohorts=len(known)>1,
                   next_action='REVIEW_RECURRING_HYPOTHESIS' if len(known)>1 else 'COLLECT_SEPARATE_EVIDENCE')
    report['priorities'].sort(key=lambda r:(-r['distinct_known_cohorts'],r['reason']))
    # Suggest only predefined experiments. Never interpret stored text as code.
    plans = []
    for metric, reasons, hypothesis in (
            ('opportunity_brier', {'MATCHED_CALIBRATION_REGRESSION', 'BRIER_REGRESSION', 'NO_NEUTRAL_GAIN'},
             'Recalibrate confirmed calls by observed context at unchanged coverage.'),
            ('net_bps', {'NON_POSITIVE_STRESSED_NET', 'NO_POSITIVE_NET_AFTER_COSTS', 'AFTER_COST_REGRESSION'},
             'Withhold contexts without positive prior-session net edge after removing their best session.')):
        linked = [row for row in report['priorities'] if row['reason'] in reasons]
        if linked:
            plans.append(dict(recipe='titan.fo.session-experiment.v1', metric=metric, hypothesis=hypothesis,
                              trial_ids=sorted({i for row in linked for i in row['trial_ids']}),
                              requires_separate_market_validation=True,
                              observed_cohorts=len({c for row in linked for c in row['cohort_ids']})))
    report['proposed_experiments'] = plans
    report['schema']='titan.evolve.cohort-priority.v1'
    report['limitations']=['Distinct cohort digests identify distinct inputs, not independent or nonoverlapping market observations.',
                           'Unknown cohort records cannot increase cohort counts. Review only; no automatic experiment or skill promotion.']
    return report


def main():
    from scripts.run_agent_evaluation_v2 import _publish,_same_path
    from nexus_titan.self_improvement.engine import LearningStore
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--learning-db',type=Path,required=True)
    parser.add_argument('--trial',nargs='+',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    db=args.learning_db.resolve()
    if any(_same_path(args.output,p) for p in [db,*[Path(str(db)+s) for s in ('-wal','-shm','-journal')]]):
        parser.error('Output must not overwrite database or its sidecars')
    report=cohort_priorities(LearningStore(db,read_only=True),args.trial)
    _publish(report,args.output)
    return 0


if __name__=='__main__':
    raise SystemExit(main())
