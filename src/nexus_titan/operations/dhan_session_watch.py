"""Linux owner-started intraday observer. No stored credentials or automatic rearming."""
from datetime import datetime, time
import fcntl
import getpass
import json
import os
from pathlib import Path
import signal
import sqlite3
import re
import sys
from time import sleep
import warnings

from nexus_titan.operations import dhan_monitor as m
from nexus_titan.operations.dhan_strategy import Simulation
from nexus_titan.data.dhan_readonly import check


def now():
    return datetime.now(m.feed.IST)


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def delay_fields(info):
    if not info:
        return {}
    check(set(info) == {"reason", "leg", "ms", "attempt"})
    check(info["reason"] in ("STALE_TRADE", "PAIR_TIME_SKEW"))
    check(info["leg"] in m.book.LEGS+("NIFTY_PAIR", "BANKNIFTY_PAIR"))
    check(type(info["ms"]) is int and 2000 <= info["ms"] < 86400000)
    check(type(info["attempt"]) is int and 1 <= info["attempt"] <= 6)
    return {"delay": info}


def gap_fields(report):
    if "gap" not in report:
        check("delta" not in report)
        return {}
    label = report["gap"]
    check(label in {cause+"_"+leg for cause in ("AGE", "PACKET", "UPDATES", "SKEW", "TIME", "VOLUME", "BOTH") for leg in m.book.LEGS})
    if "delta" not in report:
        return {"gap": label}
    d = report["delta"]
    check(type(d) is dict and set(d) == {"seconds", "volume", "source"})
    stage = report.get("action", "PAUSED_"+report.get("stage", ""))
    check((stage, d["source"]) in (("PAUSED_REGRESSION","WS"), ("PAUSED_REST_WAIT","REST")))
    t, v = d["seconds"], d["volume"]
    check(type(t) is int and abs(t) < 86400 and type(v) is int and abs(v) < 2**32)
    check(t < 0 or v < 0)
    check(label.split("_")[0] == ("BOTH" if t < 0 and v < 0 else "TIME" if t < 0 else "VOLUME"))
    return {"gap": label, "delta": d}


class Journal:
    def __init__(self, directory):
        self.root = directory
        self.sim = Simulation()
        self.db = sqlite3.connect(directory/"events.sqlite", timeout=3)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, kind TEXT, snapshot TEXT, report TEXT)")
        if self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0] != 0:
            self.db.close()
            raise ValueError("Existing session")
        self.write("START", self.sim.summary("STARTING"))

    def write(self, kind, report, snap=None):
        with self.db:
            self.db.execute("INSERT INTO events(kind,snapshot,report) VALUES(?,?,?)",
                            (kind, encode(snap), encode(report)))

    def poll(self):
        if os.path.lexists(self.root/"STOP"):
            raise m.EmergencyStop()

    def observe(self, snap):
        self.poll()
        result = self.sim.step(snap)
        self.write("QUOTE", result, snap)
        return self.sim.halted

    def publish(self, report):
        self.sim.pause()
        row = self.sim.summary("PAUSED_"+report["stage"])
        row.update(delay_fields(report.get("delay")))
        row.update(gap_fields(report))
        self.write("PAUSE", row)

    def finish(self, report):
        self.sim.pause()
        row = self.sim.summary("UNRESOLVED" if self.sim.position else report["status"])
        row.update(stage=report["stage"], retries=report["retries"], reason=report.get("reason"))
        row.update(delay_fields(report.get("delay")))
        row.update(gap_fields(report))
        self.write("END", row)
        self.db.close()


def read(directory, audit=False, *, interrupted=False, empty_connect=False):
    check(not interrupted or audit)
    check(not empty_connect or (audit and not interrupted))
    path = directory/"events.sqlite"
    conn = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)
    try:
        if not audit:
            return json.loads(conn.execute("SELECT report FROM events ORDER BY seq DESC LIMIT 1").fetchone()[0])
        check(conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        sim = Simulation()
        ended = False
        index = 0
        cash = m.INITIAL
        units = 0
        for seq, kind, raw, saved in conn.execute("SELECT * FROM events ORDER BY seq"):
            index += 1
            check(index == seq and not ended and (kind == "START") == (seq == 1))
            r = json.loads(saved)
            if kind == "QUOTE":
                expected = sim.step(json.loads(raw))
                if expected["fill"]:
                    fill = expected["fill"]
                    delta = fill["units"] if fill["side"] == "BUY" else -fill["units"]
                    units += delta
                    cash -= delta*fill["price"]+fill["fee"]
                    check(units >= 0 and cash >= 0)
            else:
                check(raw == "null")
                sim.pause()
                if kind == "START":
                    check(r["action"] == "STARTING")
                elif kind == "PAUSE":
                    check(r["action"] in {"PAUSED_"+stage for stage in (
                        "REGRESSION", "RECONNECT", "RECEIVE", "STALE_GAP", "CONNECT", "SUBSCRIBE", "FRAME", "REST_WAIT")})
                else:
                    check(kind == "END")
                    ended = True
                    check(r["action"] in ("HALTED", "BLOCKED", "STOPPED", "UNRESOLVED"))
                    check((r["action"] == "UNRESOLVED") == bool(units))
                expected = sim.summary(r["action"])
                if kind in ("PAUSE", "END"):
                    expected.update(gap_fields(r))
                if ended or r["action"] == "PAUSED_REST_WAIT":
                    expected.update(delay_fields(r.get("delay")))
                if ended:
                    check(type(r["retries"]) is int and 0 <= r["retries"] <= 2)
                    if r["action"] == "STOPPED":
                        check(r["stage"] == "SESSION_END" and not sim.halted)
                    if r["action"] == "HALTED":
                        check(r["stage"] in ("LOSS_LIMIT", "EMERGENCY", "MANUAL"))
                    check((r["stage"] == "LOSS_LIMIT") == sim.halted)
                    expected.update(stage=r["stage"], retries=r["retries"], reason=r["reason"])
            check(encode(expected) == saved and cash == sim.cash and units == (sim.position or {}).get("units", 0))
        if interrupted:
            check(not ended and index >= 1)
        else:
            check(ended and not units)
            if empty_connect:
                check(sim.count == 0 and r["action"] == "BLOCKED" and r["stage"] == "CONNECT"
                      and not os.path.lexists(directory/"STOP"))
            else:
                check(sim.count > 0)
        return r
    finally:
        conn.close()


def worker(root, client, token, refs, clock=now, pause=sleep):
    journal = Journal(root)
    try:
        started = clock()
        check(started.weekday() < 5 and time(9) <= started.time() < time(15, 20))
        while True:
            journal.poll()
            t = clock()
            check(t.date() == started.date() and t >= started)
            if t.time() >= time(9, 15):
                break
            pause(1)
        result = m.run(client, token, refs, consent=True, watch=True, clock=clock, pause=pause,
                       guard=journal, publish=journal.publish, observer=journal.observe)
    except (m.EmergencyStop, KeyboardInterrupt):
        result = dict(status="HALTED", stage="EMERGENCY", retries=0)
    except Exception:
        result = dict(status="BLOCKED", stage="STARTUP", retries=0)
    journal.finish(result)


def active(root):
    with (root/"owner.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def current(root):
    day = (root/"latest").read_text()
    check(len(day) == 10 and datetime.fromisoformat(day).date().isoformat() == day)
    return root/day


def status(root, audit=False):
    running = active(root)
    check(not audit or not running)
    directory = current(root)
    r = read(directory, audit)
    label = "PROCESS ACTIVE" if running else "PROCESS ENDED"
    if not running and "stage" not in r:
        label = "INTERRUPTED | REVIEW REQUIRED"
    age = (now()-datetime.fromisoformat(r["as_of"])).total_seconds() if r["as_of"] else None
    if running and age is not None and not 0 <= age <= 5:
        label = "STALE | CHECK FEED"
    print("REPLAY AUDIT PASS" if audit else label, r["action"], r.get("stage",""),r.get("reason") or "")
    if "gap" in r:
        print("Stream gap", gap_fields(r)["gap"])
    if "delay" in r:
        d = delay_fields(r["delay"])["delay"]
        print("REST", d["reason"], d["leg"], d["ms"], "ms | attempt", d["attempt"], "of 6")
    if (directory/"STOP").exists():
        print("STOP REQUESTED")
    print("Last sample", r["as_of"], "samples", r["samples"], "closed", r["closed"])
    print("Virtual position", (r["position"] or {}).get("leg","none"), "pending", r["pending"])
    print("INR cash", f"{r['cash']/100:.2f}", "net", "unknown" if r["net"] is None else f"{r['net']/100:.2f}",
          "fees", f"{r['fees']/100:.2f}", "| 0 broker orders")
    print("Next bid higher / signals", {k:(v["higher"], v["calls"]) for k,v in r["scores"].items()})


def check_retry(previous, last):
    check(last["action"] == "BLOCKED" and not (previous/"STOP").exists())
    if last["samples"]:
        check(last["stage"] in ("STALE_GAP", "REGRESSION") and last == read(previous, True))
        check(last["closed"] == 0 and not last["position"] and not last["pending"] and not last["halted"])
        check(last["cash"] == last["equity"] == m.INITIAL and last["fees"] == 0)
    else:
        check(last["cash"] == m.INITIAL and last["fees"] == last["closed"] == 0)


def launch(root, *, credential_loader=None):
    check(sys.stdin.isatty() and sys.stdout.isatty())
    lock = (root/"owner.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        start = now()
        check(start.weekday() < 5 and time(9) <= start.time() < time(15, 20))
        directory = root/start.date().isoformat()
        if (root/"latest").exists():
            previous = current(root)
            check(previous.name <= directory.name)
            last = read(previous)
            check("stage" in last and not last["position"] and not last["halted"])
            if previous == directory:
                check_retry(previous, last)
                print("Retry after blocked session without fills. Previous journal will be archived.")
            elif last["samples"]:
                read(previous, True)
        retry = directory.exists()
        if retry:
            check((root/"latest").exists() and previous == directory)
        print("Background simulation until 15:30 IST or earlier halt. One start per day. No broker orders.")
        check(input("Type SIM > ") == "SIM")
        refs = {s: int(input(s+" whole index > ")) for s in m.SYMBOLS}
        check(all(1000 <= v <= 999999 for v in refs.values()))
        if credential_loader is None:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                client = getpass.getpass("Dhan client ID (hidden) > ")
                token = getpass.getpass("Dhan token (hidden) > ")
        else:
            client, token = credential_loader(start)
        check(re.fullmatch("[0-9]{1,24}", client) and re.fullmatch("[A-Za-z0-9._~-]{1,4096}", token))
        check(now().date() == start.date())
        if retry:
            check(not (directory/"STOP").exists())
            directory.rename(root/(directory.name+"-blocked-"+now().strftime("%H%M%S%f")))
        directory.mkdir(mode=0o700)
        pointer = root/"latest.tmp"
        pointer.write_text(directory.name)
        os.replace(pointer, root/"latest")
        pid = os.fork()
        if pid == 0:
            try:
                os.setsid()
                signal.signal(signal.SIGHUP, signal.SIG_IGN)
                with open(os.devnull, "r+b", buffering=0) as dev:
                    for fd in range(3):
                        os.dup2(dev.fileno(), fd)
                worker(directory, client, token, refs)
                os._exit(0)
            except BaseException:
                os._exit(2)
        del client, token
    finally:
        lock.close()
    print("Started simulation worker. Checking first status...", flush=True)
    for _ in range(20):
        sleep(1)
        if not active(root):
            break
        if (directory/"events.sqlite").exists():
            try:
                if read(directory)["samples"] >= 2:
                    break
            except (sqlite3.Error, TypeError):
                pass
    status(root)


def main():
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    root = Path.cwd()/"sessions"
    root.mkdir(mode=0o700, exist_ok=True)
    try:
        args = sys.argv[1:]
        if not args:
            launch(root)
        elif args == ["--stop"]:
            (current(root)/"STOP").touch(mode=0o600)
            print("Stop requested for this simulation. Check --status.")
        elif args in (["--status"], ["--audit"]):
            status(root, args == ["--audit"])
        else:
            raise ValueError()
        return 0
    except (KeyboardInterrupt, Exception):
        print("BLOCKED | Check session hours, existing run, credentials or incomplete journal. No auto-restart.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
