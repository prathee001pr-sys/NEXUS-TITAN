"""Run or read a disposable research probe. No service or trading authority."""

import argparse, fcntl, json, os, stat, subprocess, sys, tempfile, time
from pathlib import Path
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.agent_readiness import EXPECTED, SPECIALIST_ROLES

CHECKS = set(
    "runtime queue_reopen UP DOWN veto risk consensus cycle memory_reopen".split()
)
LIMIT = 1200


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def valid(report, now):
    if type(report) != dict or set(report) != {
        "time_utc",
        "synthetic",
        "production_verified",
        "checks",
        "role_policy",
        "specialists",
        "passed",
    }:
        return False
    if (
        report["passed"] is not True
        or report["synthetic"] is not True
        or report["production_verified"] is not False
    ):
        return False
    for field, expected in [("checks", CHECKS), ("role_policy", set(SPECIALIST_ROLES))]:
        group = report[field]
        if (
            type(group) != dict
            or set(group) != expected
            or not all(x is True for x in group.values())
        ):
            return False
    if report["specialists"] != EXPECTED:
        return False
    try:
        t = datetime.fromisoformat(report["time_utc"])
        return t.tzinfo == timezone.utc and 0 <= now - t.timestamp() <= LIMIT
    except (ValueError, TypeError, OverflowError):
        return False


def private(folder):
    s = folder.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
        raise ValueError("private directory required")


def write(folder, state, name="latest.json"):
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as f:
        json.dump(state, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, folder / name)


def status(folder, now):
    try:
        private(folder)
        path = folder / "latest.json"
        s = path.lstat()
        if (
            not stat.S_ISREG(s.st_mode)
            or s.st_mode & 0o077
            or s.st_uid != os.getuid()
            or s.st_size > 16384
        ):
            return "INVALID"
        data = json.loads(path.read_bytes(), object_pairs_hook=unique)
        if type(data) != dict or set(data) != {"state", "at", "report"}:
            return "INVALID"
        at = data["at"]
        if type(at) != int or at > now:
            return "INVALID"
        if now - at > LIMIT:
            return "STALE"
        if data["state"] == "PASS":
            return "PASS" if valid(data["report"], now) else "INVALID"
        if data["state"] in ("TIMEOUT", "FAILED", "RUNNING") and data["report"] is None:
            return data["state"]
    except FileNotFoundError:
        return "MISSING"
    except (ValueError, TypeError, OSError, RecursionError):
        pass
    return "INVALID"


WINDOW = 144
LANES = {
    **EXPECTED,
    **dict.fromkeys(SPECIALIST_ROLES, True),
    **dict.fromkeys(CHECKS, True),
}


def evidence(raw, start, end):
    """Allow only explicit outcomes. Never store exception text or unknown fields."""
    unavailable = dict.fromkeys(LANES, "UNKNOWN")
    try:
        r = json.loads(raw, object_pairs_hook=unique)
        stamp = datetime.fromisoformat(r["time_utc"])
        if (
            stamp.tzinfo != timezone.utc
            or not start <= stamp.timestamp() <= end
            or r["synthetic"] is not True
            or r["production_verified"] is not False
        ):
            return unavailable
        out = {}
        for key, items in [
            ("specialists", EXPECTED),
            ("role_policy", SPECIALIST_ROLES),
            ("checks", CHECKS),
        ]:
            group = r[key]
            for name in items:
                if name not in group:
                    out[name] = "MISSING"
                elif (
                    type(group[name]) is type(LANES[name])
                    and group[name] == LANES[name]
                ):
                    out[name] = "MATCH"
                else:
                    out[name] = "MISMATCH"
        return out
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError, IndexError):
        return unavailable


def history(folder):
    private(folder)
    path = folder / "history.json"
    try:
        s = path.lstat()
    except FileNotFoundError:
        return []
    if (
        not stat.S_ISREG(s.st_mode)
        or s.st_mode & 0o077
        or s.st_uid != os.getuid()
        or s.st_size > 524288
    ):
        raise ValueError("unsafe history")
    rows = json.loads(path.read_bytes(), object_pairs_hook=unique)
    if type(rows) != list or len(rows) > WINDOW:
        raise ValueError("invalid history")
    for r in rows:
        if (
            type(r) != dict
            or set(r) != {"at", "state", "results"}
            or type(r["at"]) != int
            or r["at"] < 0
            or r["state"] not in ("PASS", "TIMEOUT", "FAILED")
            or type(r["results"]) != dict
            or set(r["results"]) != set(LANES)
            or any(
                x not in ("MATCH", "MISSING", "MISMATCH", "UNKNOWN")
                for x in r["results"].values()
            )
            or (
                r["state"] == "PASS"
                and any(x != "MATCH" for x in r["results"].values())
            )
        ):
            raise ValueError("invalid sample")
    return rows


def summarize(folder, now):
    rows = history(folder)
    current = status(folder, now)
    if current == "PASS" and (
        not rows
        or rows[-1]["state"] != "PASS"
        or not 0 <= now - rows[-1]["at"] <= LIMIT
    ):
        current = "INVALID"
    lanes = {}
    for name in sorted(LANES):
        failures = unknown = recoveries = 0
        last_match = last_failure = None
        pending = False
        for row in rows:
            outcome = row["results"][name]
            if outcome == "UNKNOWN":
                unknown += 1
            elif outcome == "MATCH":
                last_match = row["at"]
                recoveries += int(pending)
                pending = False
            else:
                failures += 1
                pending = True
                last_failure = row["at"]
        lanes[name] = dict(
            last_observed=rows[-1]["results"][name] if rows else "UNKNOWN",
            failures=failures,
            unknown=unknown,
            recoveries=recoveries,
            last_failure=last_failure,
            last_match=last_match,
        )
    return dict(
        synthetic=True,
        production_verified=False,
        current=current,
        samples=len(rows),
        last_at=rows[-1]["at"] if rows else None,
        lanes=lanes,
    )


def run(folder):
    folder.mkdir(mode=0o700, exist_ok=True)
    private(folder)
    with os.fdopen(
        os.open(folder / "probe.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600),
        "r+",
    ) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "BUSY"
        start = time.time()
        write(folder, dict(state="RUNNING", at=int(start), report=None))
        state = "FAILED"
        report = None
        raw = None
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-IS",
                    str(ROOT / "scripts/agent_readiness.py"),
                    "--json",
                ],
                timeout=90,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
            )
            raw = result.stdout
            candidate = json.loads(result.stdout, object_pairs_hook=unique)
            if (
                valid(candidate, time.time())
                and datetime.fromisoformat(candidate["time_utc"]).timestamp() >= start
            ):
                state = "PASS"
                report = candidate
        except subprocess.TimeoutExpired:
            state = "TIMEOUT"
        except subprocess.CalledProcessError as exc:
            raw = exc.stdout
        except (OSError, ValueError, RecursionError):
            pass
        end = time.time()
        item = dict(state=state, at=int(end), results=evidence(raw, start, end))
        try:
            records = history(folder)
            write(folder, (records + [item])[-WINDOW:], "history.json")
        except (ValueError, OSError, RecursionError):
            state, report = "FAILED", None
        write(folder, dict(state=state, at=int(end), report=report))
        return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["run", "status", "history"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.mode == "history":
        try:
            summary = summarize(args.directory, time.time())
        except (ValueError, OSError, RecursionError):
            print("History unavailable")
            return 1
        print(json.dumps(summary, sort_keys=True))
        return 0 if summary["current"] == "PASS" else 1
    state = (
        run(args.directory)
        if args.mode == "run"
        else status(args.directory, time.time())
    )
    print("ISOLATED SYNTHETIC PROBE", state)
    if state == "PASS":
        print(
            "12 specialist outcomes | 8 role policies | 9 checks | production unverified"
        )
    return 0 if state == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
