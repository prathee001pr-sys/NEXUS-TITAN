"""Integrate F&O pattern research with existing Stage118 and Stage120; no orders."""
from dataclasses import asdict
from hashlib import sha256
import json
import sys
from nexus_titan.operations.stage118_titan_learn import LearningEvidenceLibrary
from nexus_titan.operations.stage120_governed_learning_advisor import propose_learning_hypothesis
from nexus_titan.evolve.governance import GovernedEvolveService
from nexus_titan.research.fo_candlesticks395 import PATTERNS,RULE_VERSION

TITLE="Indian F&O candlestick knowledge concepts"
def description(name):
    n,direction,_=PATTERNS[name]
    return (f"{name.replace('_',' ')}: {n}-bar {direction} pattern hypothesis. "
            "Closed-bar geometry, preceding context, separate next-bar confirmation and "
            "cost-adjusted independent evaluation required. No trading permission.")

def import_concepts(library, *, reference, rights):
    """Explicitly authorized source reference; uses existing evidence schema and dedup."""
    if not isinstance(library,LearningEvidenceLibrary):raise TypeError("existing library required")
    return {name:library.ingest_excerpt(kind="pdf",title=TITLE,reference=reference,rights=rights,
                citation_anchor=f"page:{page}",excerpt=description(name))
            for name,(_,_,page) in PATTERNS.items()}

def propose_pattern(library, governance, *, name,evidence_id,instrument,timeframe):
    """Explicit proposal only; not approval, execution or learned strategy promotion."""
    if name not in PATTERNS:raise ValueError("unknown pattern")
    ev=library.get(evidence_id)
    if (ev.title!=TITLE or ev.kind!="pdf" or ev.citation_anchor!=f"page:{PATTERNS[name][2]}"
            or ev.fingerprint!=sha256(description(name).encode()).hexdigest()
            or library.get_excerpt_text(evidence_id)!=description(name)
            or ev.confidence not in ("UNVERIFIED","SUPPORTED")):
        raise ValueError("mismatched or unusable pattern evidence")
    return propose_learning_hypothesis(library,governance,evidence_id=evidence_id,
        entry_rule=f"Test {name} v{RULE_VERSION} on closed bars and separately confirmed later observation",
        exit_rule="Predeclare exit and price execution model before holdout; no same-bar fills",
        risk_rule="Research only; full simulated costs and unchanged independent risk veto",
        instrument=instrument,timeframe=timeframe)

def catalog():
    return dict(version=RULE_VERSION,patterns={k:dict(bars=n,direction=d,page=p) for k,(n,d,p) in PATTERNS.items()},
                research_only=True,trade_authorized=False,live_trading_enabled=False,promotion=False)

def demo():
    from tempfile import TemporaryDirectory
    from pathlib import Path
    with TemporaryDirectory() as tmp,LearningEvidenceLibrary(Path(tmp)/"demo.sqlite") as lib:
        a=import_concepts(lib,reference="SYNTHETIC_AUTHORIZED_TEST_REFERENCE",rights="EXPLICITLY_AUTHORIZED")
        b=import_concepts(lib,reference="SYNTHETIC_AUTHORIZED_TEST_REFERENCE",rights="EXPLICITLY_AUTHORIZED")
        g=GovernedEvolveService()
        proposal=propose_pattern(lib,g,name="hammer",evidence_id=a["hammer"].evidence_id,
                                 instrument="NIFTY",timeframe="5m")
        assert a==b and len(lib.excerpts())==26 and g.snapshot().experiment_count==1
        return dict(catalog_count=len(a),idempotent_import=True,proposal_status=proposal.status,
                    research_only=True,synthetic_only=True,production_library_written=False,
                    live_trading_enabled=False,promotion=False,broker_orders=0)

def main():
    args=sys.argv[1:]
    if args==["--knowledge-catalog"]:out=catalog()
    elif args==["--knowledge-demo"]:out=demo()
    else:return 1
    print("FO KNOWLEDGE 395",json.dumps(out,sort_keys=True,allow_nan=False));return 0
