"""Periodic local replay. Separate private ledger, no source queue writes."""

import argparse, fcntl, hashlib, json, os, re, sqlite3, sys, time
from contextlib import closing, contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.agent_job_review import latest, review


def signature(row):
    return hashlib.sha256(json.dumps(row, separators=(",", ":")).encode()).hexdigest()


def sweep(home, state):
    if home.is_symlink() or home.resolve() == state.resolve():
        raise ValueError("directory")
    state.mkdir(mode=0o700, exist_ok=True)
    st = state.lstat()
    if state.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError("permissions")
    with closing_lock(state):
        path = state / "reviews.sqlite"
        queue = home / "queue.sqlite"
        if path.is_symlink() or queue.is_symlink() or not queue.is_file():
            raise ValueError("path")
        with closing(sqlite3.connect(path)) as ledger, closing(
            sqlite3.connect(queue.absolute().as_uri() + "?mode=ro", uri=True, timeout=3)
        ) as source:
            source.execute("PRAGMA query_only=ON")
            ledger.execute("""CREATE TABLE IF NOT EXISTS reviews (
                job TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, attempts INTEGER NOT NULL,
                reviewed INTEGER NOT NULL, outcome TEXT NOT NULL, payload TEXT)""")
            rows = source.execute(
                """SELECT id,state,pin,result,attempts FROM research_jobs
            WHERE kind='contract_batch' AND dataset='synthetic' AND request_key GLOB 'android-*'
            ORDER BY created DESC,rowid DESC LIMIT 10001"""
            ).fetchall()
            if len(rows) > 10000:
                raise ValueError("capacity")
            pending = []
            failures = 0
            matched = 0
            for row in rows:
                key = row[0]
                if not re.fullmatch("[a-f0-9]{32}", key):
                    raise ValueError("key")
                old = ledger.execute(
                    "SELECT fingerprint,attempts,outcome FROM reviews WHERE job=?",
                    (key,),
                ).fetchone()
                if old and old[0] != signature(row):
                    raise ValueError("changed immutable job")
                if row[1] != "succeeded":
                    continue
                if old and old[2] == "MATCH":
                    matched += 1
                elif old and old[1] >= 3:
                    failures += 1
                else:
                    pending.append((row, old[1] if old else 0))
            done = 0
            for row, n in pending[::-1][:8]:
                key = row[0]
                try:
                    if latest(home, key) != row:
                        raise ValueError("changed")
                    result = review(home, key)
                    if result["state"] != "REPLAY_MATCH" or latest(home, key) != row:
                        raise ValueError("incomplete")
                    payload = json.dumps(result, allow_nan=False, sort_keys=True)
                except Exception:
                    payload = None
                with ledger:
                    ledger.execute(
                        "INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?,?)",
                        (
                            key,
                            signature(row),
                            n + 1,
                            int(time.time()),
                            "MATCH" if payload else "BLOCKED",
                            payload,
                        ),
                    )
                if payload:
                    done += 1
                else:
                    failures += 1
            head = rows[0] if rows else None
            if latest(home) != head:
                raise ValueError("new work arrived")
            newest = None
            if head and head[1] == "succeeded":
                stored = ledger.execute(
                    "SELECT payload FROM reviews WHERE job=?", (head[0],)
                ).fetchone()
                if stored and stored[0]:
                    newest = json.loads(stored[0])
            return dict(
                synthetic=True,
                production_verified=False,
                new_reviews=done,
                previous_matches=matched,
                blocked=failures,
                backlog=max(0, len(pending) - 8),
                latest_state=head[1] if head else "empty",
                latest_review=newest,
            )


@contextmanager
def closing_lock(state):
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("home", type=Path)
    parser.add_argument("state", type=Path)
    args = parser.parse_args()
    try:
        r = sweep(args.home, args.state)
    except Exception:
        sys.exit("AUTO REVIEW BLOCKED")
    print(
        "SYNTHETIC ONLY | new",
        r["new_reviews"],
        "previous",
        r["previous_matches"],
        "blocked",
        r["blocked"],
        "backlog",
        r["backlog"],
    )
    print("Latest job", r["latest_state"])
    v = r["latest_review"]
    if v:
        print(v["state"], v["job"], v["report_hash"], v["reviewed_utc"])
        print(
            "Stress vetoes",
            sum(x["stress_vetoes"] for x in v["contracts"].values()),
            "Self analysis",
            v["self_analysis"],
        )
    sys.exit(1 if r["blocked"] else 0)
