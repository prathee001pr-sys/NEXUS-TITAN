"""Existing Stage118 library and Stage120 governance bridge for trade-print concepts."""
from datetime import datetime,timedelta,timezone
from hashlib import sha256
import json
import sys
from nexus_titan.operations.stage118_titan_learn import LearningEvidenceLibrary
from nexus_titan.operations.stage120_governed_learning_advisor import propose_learning_hypothesis
from nexus_titan.evolve.governance import GovernedEvolveService
from nexus_titan.research.fo_orderflow415 import VERSION,TradePrint,TradeWindow,analyze
from nexus_titan.operations.fo_knowledge395 import import_concepts as candles
from nexus_titan.operations.fo_structure_knowledge405 import import_concepts as structure

TITLE="F&O trade-print order-flow research specification"
DESCRIPTIONS={
    "trade_print_provenance":"explicit contract, sequence, exchange/receipt timestamps, tick and declared feed coverage; provider claims independently unverified",
    "volume_profile":"exact trade-price quantity aggregation, not OHLCV approximation",
    "point_of_control":"maximum-volume traded price; ties resolved to lower price",
    "value_area":"contiguous expansion from POC to at least 70 percent volume; larger adjacent bin first, ties lower",
    "trade_vwap":"exact price-paise times trade quantity numerator over total trade quantity",
    "aggressor_delta":"explicit signed BUY minus SELL quantity; any unknown side disables signed results",
    "cumulative_volume_delta":"within-window signed quantity accumulation; no stitching across sessions or gaps",
    "price_level_delta":"signed quantity by traded price, disabled for incomplete side coverage",
    "absorption_hypothesis":"large signed imbalance with low observed price movement; not proof of hidden liquidity",
    "flow_coverage_veto":"reject unavailable or unsealed windows, missing sequence, mixed contract, off-tick and time regression",
}
CONCEPTS=tuple(DESCRIPTIONS)

def description(name):
    if name not in DESCRIPTIONS:raise ValueError("unknown concept")
    return f"{name}: v{VERSION} {DESCRIPTIONS[name]}; research only, independent validation required."

def import_concepts(library,*,reference,rights):
    if not isinstance(library,LearningEvidenceLibrary):raise TypeError("existing library required")
    return {name:library.ingest_excerpt(kind="article",title=TITLE,reference=reference,rights=rights,
            citation_anchor="section:"+name,excerpt=description(name)) for name in CONCEPTS}

def propose_flow(library,governance,*,name,evidence_id,instrument,timeframe):
    e=library.get(evidence_id);desc=description(name)
    if (e.kind!="article" or e.title!=TITLE or e.citation_anchor!="section:"+name
        or e.fingerprint!=sha256(desc.encode()).hexdigest() or library.get_excerpt_text(evidence_id)!=desc
        or e.confidence not in ("UNVERIFIED","SUPPORTED")):raise ValueError("unusable evidence")
    return propose_learning_hypothesis(library,governance,evidence_id=evidence_id,
        entry_rule=f"Evaluate {name} v{VERSION} only after sealed window availability and independent provenance review",
        exit_rule="Prespecify subsequent executable observations; include costs and missing data",
        risk_rule="Research only; unchanged risk veto and permissions",instrument=instrument,timeframe=timeframe)

def catalog():
    return dict(version=VERSION,concepts=DESCRIPTIONS,research_only=True,actual_feed_verified=False,
                production_library_written=False,promotion=False,broker_orders=0)

def fixture():
    t=datetime(2026,12,21,4,tzinfo=timezone.utc);contract="SYNTHETIC_NIFTY_FUT"
    data=[(10000,50,"BUY"),(10005,60,"BUY"),(10000,30,"BUY"),(10005,10,"SELL")]
    prints=tuple(TradePrint(contract,i+1,t+timedelta(seconds=i),t+timedelta(seconds=i,milliseconds=20),*v)
                for i,v in enumerate(data))
    w=TradeWindow(contract,t,t+timedelta(seconds=4),t+timedelta(seconds=5),1,len(prints),5,
                  "SYNTHETIC","synthetic_example",True,"SYNTHETIC")
    return w,prints

def demo():
    from tempfile import TemporaryDirectory
    from pathlib import Path
    with TemporaryDirectory() as tmp,LearningEvidenceLibrary(Path(tmp)/"demo.sqlite") as lib:
        a=candles(lib,reference="SYNTHETIC_CANDLE_SPEC",rights="USER_OWNED")
        b=structure(lib,reference="SYNTHETIC_STRUCTURE_SPEC",rights="USER_OWNED")
        c=import_concepts(lib,reference="SYNTHETIC_FLOW_SPEC",rights="USER_OWNED")
        again=import_concepts(lib,reference="SYNTHETIC_FLOW_SPEC",rights="USER_OWNED")
        p=propose_flow(lib,GovernedEvolveService(),name="absorption_hypothesis",
                       evidence_id=c["absorption_hypothesis"].evidence_id,instrument="NIFTY",timeframe="4s")
        w,prints=fixture()
        return dict(candle_concepts=len(a),structure_concepts=len(b),flow_concepts=len(c),
                    total_concepts=len(lib.excerpts()),idempotent=c==again,proposal_status=p.status,
                    synthetic_only=True,flow=analyze(w,prints,as_of=w.sealed_at),production_library_written=False,
                    actual_feed_verified=False,broker_orders=0,promotion=False,live_trading_enabled=False)

def main():
    if sys.argv[1:]==["--flow-catalog"]:out=catalog()
    elif sys.argv[1:]==["--flow-demo"]:out=demo()
    else:return 1
    print("FO FLOW 415",json.dumps(out,default=lambda v:v.isoformat(),sort_keys=True,allow_nan=False));return 0
