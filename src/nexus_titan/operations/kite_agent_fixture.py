"""Two deterministic diagnostic specialists for offline option portfolio tests.

The strategy revision binds this fixture's code and parameters. No registration,
promotion, live quotes, external calls or paper gateway interaction.
"""
from pathlib import Path
import hashlib
import json

from nexus_titan.data.kite_stream import decode_full
from nexus_titan.intelligence.consensus import SignalProposal
from nexus_titan.operations.kite_portfolio import FRESH, SyntheticPortfolio, digest, require


def sample_proposals(book, observations, *, units):
    """Use three consecutive synthetic full packets ending at the decision."""
    require(type(book) is SyntheticPortfolio and book.master.synthetic is True,
            "Isolated test portfolio required")
    require(type(observations) in (list, tuple) and len(observations) == 3,
            "Three observations required")
    ticks = []
    for raw, received in observations:
        require(type(raw) is bytes and len(raw)==188, "Single full packet required")
        t, = decode_full(raw,book.master,received)
        q = t.quote
        require(q.received_time-t.traded <= FRESH, "Old trade")
        if ticks:
            prior = ticks[-1]
            require(q.contract == prior.quote.contract and q.source_time > prior.quote.source_time
                    and q.received_time > prior.quote.received_time and t.traded >= prior.traded
                    and t.volume > prior.volume, "Noncausal or mismatched evidence")
        ticks.append(t)
    a,b,c = ticks
    require(c.quote.received_time-a.quote.source_time <= FRESH,"Window too wide")
    q = c.quote
    require(type(units) is int and 0 < units <= 10**6 and units%q.contract.lot_size==0,
            "Invalid whole lots")
    rising = a.last < b.last < c.last
    liquid = (q.ask-q.bid <= 2*q.contract.tick_size and min(q.bid_qty,q.ask_qty) >= units)
    prices = [(str(t.last),t.volume,t.traded.isoformat()) for t in ticks]
    ref = digest(json.dumps([q.master_sha256,q.contract.key,prices]))
    return (SignalProposal("trend","BUY" if rising else "HOLD",
                           "Three rising samples" if rising else "No rising sequence",
                           ref,"Price reversal"),
            SignalProposal("liquidity","BUY" if liquid else "HOLD",
                           "Two-sided size and spread pass" if liquid else "Depth insufficient",
                           q.payload_sha256,"Quote expiry or spread change"))


def replay_signal(book, eid, observations, *, units, stop, target, limit, bps=0):
    votes = sample_proposals(book, observations, units=units)
    frame, received = observations[-1]
    code = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    revision = digest(json.dumps([code, units, stop, target, limit, bps]))
    return book.tick(eid,received,frame,votes=votes,units=units,stop=stop,target=target,
                     limit=limit,bps=bps,regime="trend" if votes[0].action=="BUY" else "range",
                     revision=revision)
