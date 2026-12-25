"""Foreground safety rehearsal and latched restart verification. Read-only market data."""
import fcntl
import getpass
import json
import os
from pathlib import Path
import sys
from time import sleep
import warnings

from nexus_titan.operations import dhan_monitor as m
from nexus_titan.data.dhan_readonly import check

EXPECTED = ["START", "HOLD", "STALE_GAP", "RECONNECT", "FRESH", "CLOSED",
            "LOSS_PROBE", "STOP_REQUEST", "EMERGENCY"]


def sync_dir(root):
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def request_stop(root):
    # The existence of the marker, including an empty one after a crash, vetoes entry.
    with (root/"STOP").open("a") as handle:
        os.fsync(handle.fileno())
    sync_dir(root)


def loss_probe():
    # Isolated balances, never posted to the simulated quote ledger.
    edge = m.INITIAL-m.LOSS_LIMIT
    return [m.book.loss_stop(edge+n, m.INITIAL, m.LOSS_LIMIT) for n in (1, 0, -1)]


class Guard:
    def __init__(self, root, mode, pause=sleep):
        check(mode in ("DRILL", "WATCH"))
        self.root = root
        self.path = root/"state.json"
        self.mode = mode
        self.pause = pause
        self.events = []
        self.held = False
        self.recovered = False
        self.probe = []
        self.last = {}
        self.trace = []

    def poll(self):
        if os.path.lexists(self.root/"STOP"):
            raise m.EmergencyStop()

    def record(self, event, report, final=False):
        if event != "HEARTBEAT":
            self.events.append(event)
            self.trace.append(dict(event=event, samples=report.get("samples", 0),
                                   connections=report.get("connections", 0),
                                   cycles=len(report.get("cycles", [])),
                                   as_of=report.get("as_of")))
        self.last = dict(schema="guard.v1", mode=self.mode, events=list(self.events),
                         finalized=final, probe=self.probe, trace=list(self.trace), report=dict(report))
        m.save(self.path, self.last)
        sync_dir(self.root)
        if event != "HEARTBEAT" or report.get("samples", 0) % 10 == 0:
            print(event, "samples", report.get("samples", 0), flush=True)

    def start(self):
        self.poll()
        check(not self.path.exists())
        self.record("START", {})

    def publish(self, report):
        self.poll()
        if report["status"] == "PAUSED":
            self.record(report["stage"], report)
        elif self.mode == "DRILL" and not self.held:
            check(not report["cycles"])
            self.held = True
            self.record("HOLD", report)
            self.pause(6)
            self.poll()
        elif self.mode == "DRILL" and not self.recovered:
            check(self.events == EXPECTED[:4] and report["connections"] == 2
                  and report["samples"] == 2 and not report["cycles"])
            self.recovered = True
            self.record("FRESH", report)
        else:
            self.record("HEARTBEAT", report)

    def closed(self, report):
        self.poll()
        self.record("CLOSED", report)
        if self.mode == "DRILL" and not report["audit"]["loss_stop"]:
            check(self.recovered and self.events == EXPECTED[:6])
            self.probe = loss_probe()
            check(self.probe == [False, True, True])
            self.record("LOSS_PROBE", report)
            self.record("STOP_REQUEST", report)
            request_stop(self.root)
            self.poll()
            raise ValueError("Stop marker missing")

    def finish(self, result):
        request_stop(self.root)
        self.record(result["stage"], result, final=True)


def recover(root):
    """A new process can verify a halted rehearsal, never continue it."""
    path = root/"state.json"
    if not (root/"STOP").exists():
        request_stop(root)
        raise ValueError("Interrupted, locked")
    state = json.loads(path.read_text(), object_pairs_hook=m.feed._pairs)
    check(state["schema"] == "guard.v1" and state["mode"] == "DRILL" and state["finalized"] is True)
    check(state["events"] == EXPECTED and state["probe"] == loss_probe() == [False, True, True])
    trace = state["trace"]
    check([row["event"] for row in trace] == EXPECTED)
    check([row["samples"] for row in trace] == [0, 1, 1, 1, 2, 3, 3, 3, 3])
    check([row["connections"] for row in trace] == [0, 1, 1, 1, 2, 2, 2, 2, 2])
    check([row["cycles"] for row in trace] == [0, 0, 0, 0, 0, 1, 1, 1, 1])
    check(m.datetime.fromisoformat(trace[4]["as_of"]) - m.datetime.fromisoformat(trace[1]["as_of"])
          > m.timedelta(seconds=5))
    result = state["report"]
    check(result["schema"] == "dhan-shadow.v1" and result["simulation_only"] is True)
    check(result["status"] == "HALTED" and result["stage"] == "EMERGENCY")
    check(result["connections"] == 2 and result["samples"] == 3 and result["retries"] == 1)
    check(result["initial_paise"] == m.INITIAL and result["loss_limit_paise"] == m.LOSS_LIMIT)
    check(result["broker_orders_transmitted"] == 0 and result["live_trading_authorized"] is False
          and result["paper_order_authorized"] is False and result["strategy_promotion_authorized"] is False)
    check(len(result["cycles"]) == 1)
    cycle = result["cycles"][0]
    check(trace[4]["as_of"] == cycle["first"]["received"])
    check(result["as_of"] == cycle["last"]["received"] == trace[-1]["as_of"])
    check(result["schedule"] == m.book.CONFIG.version and result["slippage_paise_per_unit"] == m.book.SLIP)
    check(result["brokerage_rupees"] == m.book.CONFIG.option_brokerage_flat)
    audit = m.book.audit(result["cycles"], m.INITIAL, m.LOSS_LIMIT)
    check(result["audit"] == audit and not audit["loss_stop"] and audit["open_units"] == 0)
    try:
        Guard(root, "DRILL").poll()
    except m.EmergencyStop:
        return audit
    raise ValueError("Restart was not blocked")


def session(root):
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.argv[1:] == ["--status"]:
        state = json.loads((root/"state.json").read_text(), object_pairs_hook=m.feed._pairs)
        report = state["report"]
        print("LAST SAVED", state["events"][-1], "samples", report.get("samples", 0),
              "stop marker", os.path.lexists(root/"STOP"), "finalized", state["finalized"])
        return 0
    if sys.argv[1:] == ["--stop"]:
        request_stop(root)
        print("STOP REQUEST SAVED")
        return 0
    with (root/"run.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if sys.argv[1:] == ["--verify"]:
            audit = recover(root)
            print("RESTART AUDIT PASS | HALT LATCHED | open units", audit["open_units"],
                  "| simulated fills", audit["fills"], "| 0 broker orders")
            return 0
        check(len(sys.argv) == 1 and sys.stdin.isatty() and sys.stdout.isatty())
        if (root/"state.json").exists() or os.path.lexists(root/"STOP"):
            request_stop(root)
            print("HALT LATCHED. No connection. Use --verify for previous drill.")
            return 1
        print("Read-only simulation. DRILL tests stale pause and emergency halt. WATCH monitors up to 30 min.")
        mode = input("Type DRILL or WATCH > ")
        guard = Guard(root, mode)
        refs = {s: int(input(s+" index level > ")) for s in m.SYMBOLS}
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            client = getpass.getpass("Dhan client ID (hidden) > ")
            token = getpass.getpass("Dhan token (hidden) > ")
        guard.start()
        result = m.run(client, token, refs, consent=True, watch=mode == "WATCH",
                       publish=guard.publish, guard=guard)
        del token, client
        guard.finish(result)
        print("GUARD", result["status"], result["stage"], result.get("reason", ""),
              "| retries", result["retries"], "| 0 broker orders")
        if mode == "DRILL" and guard.events == EXPECTED:
            recover(root)
            print("DRILL PASS | gap injected | loss boundary simulated | emergency stop applied")
            return 0
        return 0 if mode == "WATCH" and result["status"] == "STOPPED" else 1


def main():
    try:
        return session(Path.cwd())
    except (KeyboardInterrupt, Exception):
        print("GUARD BLOCKED OR INTERRUPTED | no automatic restart")
        return 2


if __name__ == "__main__":
    sys.exit(main())
