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


def write(folder, state):
    with tempfile.NamedTemporaryFile(mode="w", dir=folder, delete=False) as f:
        json.dump(state, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, folder / "latest.json")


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
            candidate = json.loads(result.stdout, object_pairs_hook=unique)
            if (
                valid(candidate, time.time())
                and datetime.fromisoformat(candidate["time_utc"]).timestamp() >= start
            ):
                state = "PASS"
                report = candidate
        except subprocess.TimeoutExpired:
            state = "TIMEOUT"
        except (OSError, ValueError, subprocess.CalledProcessError, RecursionError):
            pass
        write(folder, dict(state=state, at=int(time.time()), report=report))
        return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["run", "status"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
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
