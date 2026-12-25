"""Private research runtime. Mount create_app() on a private WSGI socket.
Run --worker separately under the same service account. TITAN_RESEARCH_HOME
must be an owner-only directory containing service.key (random URL-safe
token), inputs/ and catalog.json mapping dataset IDs to [kind, sha256].
Place each reviewed file in inputs/ under its dataset ID without extension.
--self-test ignores production configuration and uses disposable data.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import secrets
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from scripts.research_worker_once import HANDLERS, ResearchWorker, ResearchQueue, ResearchReportStore
from nexus_titan.research_control import application, unique


def runtime(home):
    home = Path(home)
    if (not home.is_absolute() or home.is_symlink() or not home.is_dir()
            or home.stat().st_uid != os.geteuid() or home.stat().st_mode & 0o077):
        raise ValueError("Expected a private service directory")
    for name in ("inputs", "service.key", "catalog.json", "reports", "queue.sqlite"):
        if (home / name).is_symlink():
            raise ValueError("Unexpected link")
    key = home / "service.key"
    if not key.is_file() or key.stat().st_mode & 0o077:
        raise ValueError("Expected a private service key")
    catalog = json.loads((home / "catalog.json").read_text(), object_pairs_hook=unique)
    datasets, handlers = {}, {}
    for name, spec in catalog.items():
        if (not re.fullmatch("[a-zA-Z0-9_-]{1,128}", name) or type(spec) is not list
                or len(spec) != 2 or spec[0] not in HANDLERS):
            raise ValueError("Invalid catalog")
        path = home / "inputs" / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Invalid input")
        datasets[name] = path
        handlers[spec[0]] = HANDLERS[spec[0]]
    worker = ResearchWorker(ResearchQueue(home / "queue.sqlite"), datasets, handlers,
                            ResearchReportStore(home / "reports"))
    return worker, application(worker, catalog, key.read_text().strip())


def create_app():
    return runtime(os.environ["TITAN_RESEARCH_HOME"])[1]


def check(home):
    from scripts.run_contract_batch import COLUMNS

    (home / "inputs").mkdir()
    source = home / "inputs" / "synthetic"
    with source.open("x", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(COLUMNS)
        for minute in range(80):
            stamp = datetime(2026, 6, 2, 9, 15) + timedelta(minutes=minute)
            value = 100 + 8 * math.sin(minute / 5)
            for side in ("CE", "PE"):
                writer.writerow([stamp.isoformat(), value, value+1, value-1, value, 100000,
                                 "NIFTY", "2026-06-30", side, 22000, 10, 3000000, 2, 0.05])
    digest = ResearchWorker._digest(source)
    (home / "catalog.json").write_text(json.dumps({"synthetic": ["contract_batch", digest]}))
    secret = secrets.token_urlsafe(32)
    key = home / "service.key"
    key.touch(mode=0o600, exist_ok=False)
    key.write_text(secret)
    _, app = runtime(home)

    def call(path, expected, data=None, token=secret):
        raw = json.dumps(data).encode()
        env = dict(PATH_INFO=path, HTTP_AUTHORIZATION="Bearer " + token,
                   REQUEST_METHOD="POST" if data else "GET", CONTENT_TYPE="application/json",
                   CONTENT_LENGTH=str(len(raw)))
        env["wsgi.input"] = io.BytesIO(raw)
        result = []
        payload = b"".join(app(env, lambda code, headers: result.extend([code, dict(headers)])))
        if int(result[0][:3]) != expected or secret.encode() in payload:
            raise RuntimeError("Gateway check failed")
        if path.endswith("/report") and hashlib.sha256(payload).hexdigest() != result[1]["X-Report-SHA256"]:
            raise RuntimeError("Report integrity check failed")
        return json.loads(payload)

    request = dict(dataset="synthetic", request_key="probe")
    call("/jobs", 401, request, "")
    job = call("/jobs", 202, request)["id"]
    worker, _ = runtime(home)
    if not worker.run_once(matching_only=True)["result_committed"]:
        raise RuntimeError("Worker failed")
    _, app = runtime(home)
    path = "/jobs/" + job
    if call("/jobs", 202, request)["id"] != job or call(path, 200)["state"] != "succeeded":
        raise RuntimeError("Restart replay failed")
    report = call(path + "/report", 200)
    if (report["bars"] != 160 or report["contracts"] != 2 or report["source_sha256"] != digest
            or report["paper_order_authorized"] is not False or report["live_trading_authorized"] is not False):
        raise RuntimeError("Unexpected report")
    return "TITAN PASS | synthetic 160 bars | auth, queue, worker, restart, report OK"


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--self-test", action="store_true")
    mode.add_argument("--worker", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        with tempfile.TemporaryDirectory() as tmp:
            print(check(Path(tmp)))
    else:
        worker, _ = runtime(os.environ["TITAN_RESEARCH_HOME"])
        while True:
            if not worker.run_once(matching_only=True):
                time.sleep(5)
