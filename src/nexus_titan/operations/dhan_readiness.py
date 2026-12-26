"""Read-only operational evidence. Does not restart workers or change risk."""
from contextlib import closing
from datetime import datetime, time
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys

from nexus_titan.operations import dhan_session_watch as w, dhan_pulse as pulse
from nexus_titan.data.dhan_readonly import check


def inspect_interrupted(root):
    with (root/"owner.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH|fcntl.LOCK_NB)
        folder=w.current(root)
        check(not folder.is_symlink() and not (folder/"events.sqlite").is_symlink())
        r=w.read(folder,audit=True,interrupted=True)
        return dict(state="INTERRUPTED",prefix_replay="PASS",samples=r["samples"],closed=r["closed"],
                    cash=r["cash"],units=(r["position"] or {}).get("units",0),
                    pending=bool(r["pending"]),net=None if r["position"] else r["net"],
                    stop_marker=os.path.lexists(folder/"STOP"),restart_allowed=False,
                    operator_review_required=True,broker_orders=0)


def session_record(folder):
    check(not folder.is_symlink() and not (folder/"events.sqlite").is_symlink())
    r=w.read(folder,audit=True)
    with closing(sqlite3.connect((folder/"events.sqlite").as_uri()+"?mode=ro",uri=True)) as conn:
        rows=[json.loads(raw)["received"] for raw, in conn.execute("SELECT snapshot FROM events WHERE kind='QUOTE' ORDER BY seq")]
    times=[datetime.fromisoformat(t) for t in rows]
    check(times and all(t.date().isoformat()==folder.name for t in times))
    first,last=times[0],times[-1]
    minutes=len({(t.hour,t.minute) for t in times})
    gaps=sum((b-a).total_seconds()>5 for a,b in zip(times,times[1:]))
    # Report boundary evidence and coverage separately; a boundary match is not continuous coverage.
    boundary=first.time()<time(9,16) and last.time()>=time(15,29)
    clean=r["action"]=="STOPPED" and r["stage"]=="SESSION_END" and not r["position"] and not r["pending"] and not r["halted"]
    return dict(day=folder.name,replay="PASS",first=first.isoformat(),last=last.isoformat(),samples=r["samples"],
                minutes_observed=minutes,intervals_over_5s=gaps,closed=r["closed"],net=r["net"],fees=r["fees"],
                boundary_match=boundary,normal_end=clean,eligible_full_session=bool(boundary and clean and minutes==375),
                broker_orders=0)


def sessions(root):
    with (root/"owner.lock").open("rb") as lock:
        fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
        results=[]
        for folder in sorted(root.iterdir()):
            try:
                if datetime.fromisoformat(folder.name).date().isoformat()!=folder.name:
                    continue
            except ValueError:
                continue
            if not folder.is_dir() or folder.is_symlink():
                continue
            try:
                results.append(session_record(folder))
            except Exception:
                results.append(dict(day=folder.name,replay="UNVERIFIED",eligible_full_session=False))
        return dict(sessions=results,eligible_days=sum(r["eligible_full_session"] for r in results),
                    required_days=3,owner_verification_required=True,broker_orders=0)


def main():
    root=Path.cwd()/"sessions"
    try:
        args=sys.argv[1:]
        if args==["--sessions"]:
            result=sessions(root)
        elif args==["--interrupted"]:
            result=inspect_interrupted(root)
        elif args==["--monitor"]:
            result=pulse.snapshot(root)
        else:
            raise ValueError()
        print("READINESS EVIDENCE",json.dumps(result,sort_keys=True))
        print("Read-only | no rearm | no promotion | no broker orders")
        return 0
    except (Exception,KeyboardInterrupt):
        print("READINESS UNVERIFIED | active worker, invalid journal or unavailable evidence | no changes")
        return 1
