"""Stage 213: bounded, strictly causal synthetic research holdout check.

Does not establish leakage-free features, market validity, or generalization.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime,timezone,timedelta
from decimal import Context,Decimal,InvalidOperation,localcontext
import re
import hashlib
import json
from .stage211_evolve_candidate import CandidateIntakeReceipt
from .stage212_evolve_review import OfflineReviewReceipt

_SHA = re.compile(r'[0-9a-f]{64}\Z')
_MONEY = re.compile(r'-?(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,8})?\Z')

def _safe_money(value):
    if type(value) is not str or not _MONEY.fullmatch(value):
        return Decimal('NaN')
    return Decimal(value)

def _research_only(receipt):
    return all(getattr(receipt, name, None) is False for name in (
        'code_execution_authorized', 'risk_change_authorized', 'live_trading_authorized',
        'autonomous_execution_authorized', 'strategy_promotion_authorized'))

@dataclass(frozen=True,slots=True)
class ResearchObservation:
    observed_at:datetime
    subset:str
    net_pnl:str

@dataclass(frozen=True,slots=True)
class EvolveHoldoutReceipt:
    eligible_for_offline_research:bool
    evidence_sha256:str
    train_count:int
    holdout_count:int
    holdout_net_pnl:Decimal
    blockers:tuple[str,...]
    real_market_verified:bool=False
    live_trading_authorized:bool=False
    strategy_promotion_authorized:bool=False

def audit_evolve_holdout(points:tuple[ResearchObservation,...],*,candidate:CandidateIntakeReceipt,
                         review:OfflineReviewReceipt,embargo_minutes:int=1440,
                         max_holdout_loss:str='10000')->EvolveHoldoutReceipt:
    checks={'linked Stage211 research candidate':type(candidate) is CandidateIntakeReceipt and candidate.eligible_for_offline_research is True and type(candidate.blockers) is tuple and not candidate.blockers and type(candidate.candidate_sha256) is str and bool(_SHA.fullmatch(candidate.candidate_sha256)) and _research_only(candidate),
            'linked Stage212 offline review':type(review) is OfflineReviewReceipt and review.eligible_for_offline_research is True and type(review.blockers) is tuple and not review.blockers and type(review.review_sha256) is str and bool(_SHA.fullmatch(review.review_sha256)) and _research_only(review) and review.reviewer_identity_authenticated is False,
            'bounded tuples':type(points) is tuple and 4<=len(points)<=10000,
            'valid embargo':type(embargo_minutes) is int and 1<=embargo_minutes<=43200}
    try:
        threshold=_safe_money(max_holdout_loss)
    except InvalidOperation: threshold=Decimal('NaN')
    checks['bounded loss threshold']=threshold.is_finite() and threshold>=0 and threshold<=Decimal('100000000')
    times=[]; splits=[]; values=[]
    if checks['bounded tuples']:
        for p in points:
            if type(p) is not ResearchObservation or type(p.subset) is not str or p.subset not in ('TRAIN','HOLDOUT') or not isinstance(p.observed_at,datetime) or type(p.net_pnl) is not str:
                checks['typed causal observations']=False;break
            try:v=_safe_money(p.net_pnl)
            except InvalidOperation: v=Decimal('NaN')
            if not v.is_finite() or v.copy_abs()>Decimal('100000000'):
                checks['finite bounded pnl']=False;break
            try:
                if p.observed_at.utcoffset() is None:
                    raise ValueError('timezone-aware observation required')
                stamp=p.observed_at.astimezone(timezone.utc)
            except (ValueError,TypeError,OverflowError,RuntimeError):
                checks['typed causal observations']=False;break
            times.append(stamp);splits.append(p.subset);values.append(v)
        else:
            checks['typed causal observations']=True
            checks['finite bounded pnl']=True
    if type(points) is tuple and len(times)==len(points) and times:
        train=[t for t,s in zip(times,splits) if s=='TRAIN']
        holdout=[t for t,s in zip(times,splits) if s=='HOLDOUT']
        checks['strictly increasing timestamps']=all(b>a for a,b in zip(times,times[1:]))
        checks['train/holdout sizes']=len(train)>=2 and len(holdout)>=2
        checks['no interleaved holdout']=splits==['TRAIN']*len(train)+['HOLDOUT']*len(holdout)
        checks['holdout embargo']=bool(train and holdout and checks['valid embargo'] and min(holdout)-max(train)>=timedelta(minutes=embargo_minutes))
    train_count=splits.count('TRAIN');holdout_count=splits.count('HOLDOUT')
    with localcontext(Context(prec=40)):
        held=sum((p for p,s in zip(values,splits) if s=='HOLDOUT'),Decimal(0))
    checks['holdout within loss cap']=bool(checks['bounded loss threshold'] and held>=threshold.copy_negate() and type(points) is tuple and len(values)==len(points))
    blockers=tuple(k for k,ok in checks.items() if not ok)
    digest=hashlib.sha256(json.dumps({'candidate':candidate.candidate_sha256,'review':review.review_sha256,'embargo':embargo_minutes,'loss':str(threshold),'points':[(t.isoformat(),s,str(v)) for t,s,v in zip(times,splits,values)]},sort_keys=True,separators=(',',':')).encode()).hexdigest() if not blockers else ''
    return EvolveHoldoutReceipt(not blockers,digest,train_count if not blockers else 0,holdout_count if not blockers else 0,held if not blockers else Decimal(0),blockers)
