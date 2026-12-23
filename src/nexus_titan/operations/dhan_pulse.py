"""Read-only projection of the latest simulation. Never exports contracts or profile fields."""
from datetime import datetime
import fcntl
import os
from pathlib import Path
from nexus_titan.operations import dhan_session_watch as w
from nexus_titan.data.dhan_readonly import check

ENDS = {"BLOCKED", "HALTED", "STOPPED", "UNRESOLVED"}
CAUSES = {"REGRESSION", "VALIDATION", "STRATEGY", "CONTRACTS", "CLOSE", "STARTUP",
          "STALE_GAP", "PROFILE", "REAUTH", "COVERAGE_SHORT", "SESSION_EXPIRED",
          "LOSS_LIMIT", "EMERGENCY", "MANUAL", "SESSION_END", "CLOCK_INVALID",
          "REST", "RECEIVE", "CONNECT", "RECONNECT", "SUBSCRIBE", "FRAME", "REST_WAIT"}
ACTIONS = {"WAIT", "CANDIDATE", "ENTRY", "MARK", "EXIT", "GAP_EXIT", "ENTRY_LOCKED",
           "VETO_RISK", "VETO_QUOTE", "LOSS_LIMIT", "STARTING"}


def count(n):
    check(type(n) is int and 0 <= n <= 10**12)
    return n


def project(r, running, stop, now):
    check(r["simulation_only"] is True and r["live_trading_authorized"] is False
          and r["strategy_promotion_authorized"] is False and count(r["broker_orders_transmitted"]) == 0)
    n = count(r["samples"])
    stamp = datetime.fromisoformat(r["as_of"]) if r["as_of"] else None
    check(bool(stamp) == bool(n))
    age = (now-stamp).total_seconds() if stamp else None
    check(age is None or age >= 0)
    action = r["action"]
    paused = action.startswith("PAUSED_")
    check(action in ACTIONS or action in ENDS or (paused and action[7:] in CAUSES))
    cause = action[7:] if paused else r.get("stage", "")
    if action in ENDS:
        state = action
    elif not running:
        state = "INTERRUPTED"
    elif stop:
        state = "STOP_REQUESTED"
    elif r["halted"]:
        state = "HALTING"
    elif paused:
        state = "PAUSED"
    elif age is None:
        state = "STARTING"
    else:
        state = "FRESH" if age <= 5 else "STALE"
    position = r["position"]
    leg = position["leg"] if position else None
    units = count(position["units"]) if position else 0
    pending = r["pending"]
    check((not position or (leg in w.m.book.LEGS and units and pending is None))
          and (pending is None or pending in w.m.book.LEGS))
    cash = count(r["cash"])
    net = r["net"]
    if not position:
        check(net == cash-w.m.INITIAL)
    if net is not None:
        check(type(net) is int and net == count(r["equity"])-w.m.INITIAL)
    if position and state != "FRESH":
        net = None
    scores = []
    for key in ("premium", "depth"):
        s = r["scores"][key]
        check(count(s["higher"]) <= count(s["calls"]) <= 4*max(0, n-3))
        scores.extend([s["higher"], s["calls"]])
    detail = w.gap_fields(r).get("gap", "")
    return dict(gap=detail, v=278, at=int(now.timestamp()*1000), sample=int(stamp.timestamp()*1000) if stamp else None,
                state=state, cause=cause if cause in CAUSES else "", samples=n,
                closed=count(r["closed"]), cash=cash, net=net, fees=count(r["fees"]),
                leg=leg, units=units, pending=pending, scores=scores, orders=0, paper=True)


def snapshot(root=None, clock=w.now):
    root = root or Path.cwd()/"sessions"
    with (root/"owner.lock").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            running = False
        except BlockingIOError:
            running = True
        folder = w.current(root)
        db = folder/"events.sqlite"
        check(not folder.is_symlink() and not db.is_symlink())
        inode = db.stat().st_ino
        r = w.read(folder)
        if running:
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                running = False
                r = w.read(folder)
            except BlockingIOError:
                pass
        check(folder == w.current(root) and db.stat().st_ino == inode)
        check(not r["as_of"] or r["as_of"][:10] == folder.name)
        return project(r, running, os.path.lexists(folder/"STOP"), clock())
