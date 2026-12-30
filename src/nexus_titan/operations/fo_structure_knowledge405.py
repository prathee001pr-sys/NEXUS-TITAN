"""Reuse TITAN LEARN and governed EVOLVE for chart-structure hypotheses."""
from dataclasses import asdict
from datetime import datetime,timedelta,timezone
from hashlib import sha256
import json
import sys
from nexus_titan.operations.stage118_titan_learn import LearningEvidenceLibrary
from nexus_titan.operations.stage120_governed_learning_advisor import propose_learning_hypothesis
from nexus_titan.evolve.governance import GovernedEvolveService
from nexus_titan.research.fo_structure405 import (VERSION,PATTERNS,WING,TOL,BREAK_BUFFER,RETEST_BARS,scan)
from nexus_titan.research.fo_candlesticks395 import Candle

TITLE="F&O market structure research specification"
CONCEPTS=("confirmed_pivot","support_resistance","trendline","bos","choch","wick_rejection",
          "failed_break","retest_hold",*PATTERNS)

def description(name):
    if name not in CONCEPTS:raise ValueError("unknown concept")
    return (f"{name.replace('_',' ')}: v{VERSION} closed-bar chart structure research hypothesis; "
            "strict confirmed pivot availability, causal break/geometry, no same-bar execution. "
            "Independent cost-adjusted validation required before any policy selection.")

def import_concepts(library,*,reference,rights):
    if not isinstance(library,LearningEvidenceLibrary):raise TypeError("existing library required")
    return {name:library.ingest_excerpt(kind="article",title=TITLE,reference=reference,rights=rights,
                 citation_anchor="section:"+name,excerpt=description(name)) for name in CONCEPTS}

def propose_structure(library,governance,*,name,evidence_id,instrument,timeframe):
    if name not in CONCEPTS:raise ValueError("unknown concept")
    e=library.get(evidence_id)
    if (e.kind!="article" or e.title!=TITLE or e.citation_anchor!="section:"+name
            or e.fingerprint!=sha256(description(name).encode()).hexdigest()
            or library.get_excerpt_text(evidence_id)!=description(name)
            or e.confidence not in ("UNVERIFIED","SUPPORTED")):raise ValueError("unusable evidence")
    return propose_learning_hypothesis(library,governance,evidence_id=evidence_id,
            entry_rule=f"Independently test {name} v{VERSION} after event availability, never backdated",
            exit_rule="Prespecify exit and execution on later eligible quote; include failed breaks",
            risk_rule="Research only; unchanged risk veto and full costs",
            instrument=instrument,timeframe=timeframe)

def catalog():
    return dict(version=VERSION,concepts=CONCEPTS,chart_patterns=PATTERNS,
                pivot_right_bars=WING,relative_tolerance=TOL,break_buffer=BREAK_BUFFER,
                followup_bars=RETEST_BARS,research_only=True,trade_authorized=False,promotion=False)

def demo():
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from nexus_titan.operations.fo_knowledge395 import import_concepts as candles
    with TemporaryDirectory() as tmp,LearningEvidenceLibrary(Path(tmp)/"demo.sqlite") as lib:
        a=candles(lib,reference="SYNTHETIC_PATTERN_REFERENCE",rights="EXPLICITLY_AUTHORIZED")
        b=import_concepts(lib,reference="SYNTHETIC_STRUCTURE_SPEC",rights="USER_OWNED")
        again=import_concepts(lib,reference="SYNTHETIC_STRUCTURE_SPEC",rights="USER_OWNED")
        gov=GovernedEvolveService()
        r=propose_structure(lib,gov,name="bos",evidence_id=b["bos"].evidence_id,instrument="NIFTY",timeframe="5m")
        assert b==again and len(lib.excerpts())==len(a)+len(b) and r.status=="PROPOSED"
        start=datetime(2026,12,21,4,0,tzinfo=timezone.utc)
        closes=[100,102,105,102,100,98,101,104,107,104,102,99,103,108,105,101]
        bars=[Candle(start+timedelta(minutes=i),x,x+.4,x-.4,x) for i,x in enumerate(closes)]
        replay=scan(bars,as_of=bars[-1].close_time,minutes=1)
        return dict(candle_concepts=len(a),structure_concepts=len(b),total_concepts=len(lib.excerpts()),
             idempotent=True,proposal_status=r.status,synthetic_only=True,pivot_count=len(replay["pivots"]),
             events=[asdict(e) for e in replay["events"]],production_library_written=False,
             broker_orders=0,promotion=False,live_trading_enabled=False)

def main():
    args=sys.argv[1:]
    if args==["--structure-catalog"]:out=catalog()
    elif args==["--structure-demo"]:out=demo()
    else:return 1
    print("FO STRUCTURE 405",json.dumps(out,default=lambda v:v.isoformat(),sort_keys=True,allow_nan=False));return 0
