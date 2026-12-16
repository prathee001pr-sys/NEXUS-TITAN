"""Single-owner research WSGI app for a trusted server-side gateway.

Mount only on a private socket behind the owner-authenticated gateway. Use
a dedicated high-entropy service secret, never a browser or report token.
The host supplies {dataset_id: (kind, reviewed_sha256)} and a ResearchWorker.
POST /jobs with dataset, request_key and optional due (UTC seconds).
GET /jobs/<id>, GET /jobs/<id>/report or POST /jobs/<id>/cancel with {}.
No incoming paths, commands, arbitrary parameters or learning writes.
"""
import hashlib
import hmac
import json
import re
import sqlite3
from http import HTTPStatus

from .research_job_queue import KINDS


def unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("Duplicate key")
    return obj


def body(env):
    if env.get("CONTENT_TYPE") != "application/json" or env.get("HTTP_TRANSFER_ENCODING"):
        raise ValueError("Expected fixed length JSON")
    length = env.get("CONTENT_LENGTH", "")
    if not re.fullmatch(r"[1-9][0-9]{0,3}", length) or int(length) > 1024:
        raise ValueError("Request length")
    raw = env["wsgi.input"].read(int(length))
    if len(raw) != int(length):
        raise ValueError("Short body")
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    if type(obj) is not dict:
        raise ValueError("Expected object")
    return obj


def application(worker, catalog, secret):
    if (type(secret) is not str or not re.fullmatch("[a-zA-Z0-9_-]{43,128}", secret)
            or not catalog or worker.report_store is None):
        raise ValueError("Private service configuration required")
    auth = ("Bearer " + secret).encode("ascii")
    registry = {}
    for dataset, (kind, digest) in catalog.items():
        if (not re.fullmatch("[A-Za-z0-9_-]{1,128}", dataset)
                or kind not in KINDS or kind not in worker.handlers
                or not re.fullmatch("[a-f0-9]{64}", digest)
                or worker._digest(worker.datasets[dataset]) != digest):
            raise ValueError("Unreviewed dataset")
        registry[dataset] = (kind, digest)
    queue = worker.queue

    def dispatch(env):
        if not hmac.compare_digest(auth, env.get("HTTP_AUTHORIZATION", "").encode()):
            return 401, {"error": "unauthorized"}
        if env.get("HTTP_ORIGIN") or env.get("QUERY_STRING"):
            return 403, {"error": "gateway_only"}
        path = env.get("PATH_INFO", "")
        method = env.get("REQUEST_METHOD")
        if path == "/jobs" and method == "POST":
            request = body(env)
            if set(request) - {"dataset", "request_key", "due"}:
                raise ValueError("Unsupported field")
            dataset = request["dataset"]
            kind, pin = registry[dataset]
            job = queue.submit(kind, dataset, request["request_key"], due=request.get("due", 0),
                               retry_limit=1, pin=pin, max_pending=32)
            return 202, queue.status(job)
        match = re.fullmatch(r"/jobs/([0-9a-f]{32})(/report|/cancel)?", path)
        if not match:
            return 404, {"error": "unknown_route"}
        job, action = match.groups()
        status = queue.status(job)
        if not status or registry.get(status["dataset"]) != (status["kind"], status["pin"]):
            return 404, {"error": "unknown_job"}
        if action is None and method == "GET":
            return 200, status
        if action == "/cancel" and method == "POST":
            if body(env):
                raise ValueError("Unexpected parameters")
            if queue.cancel(job):
                return 200, queue.status(job)
            return 409, {"error": "not_queued"}
        if action == "/report" and method == "GET":
            if status["state"] != "succeeded":
                return 409, {"error": "report_unavailable"}
            try:
                report = worker.report_for(job)
                raw = json.dumps(report, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
                if hashlib.sha256(raw).hexdigest() != status["result"]["report_sha256"]:
                    raise ValueError("Report mismatch")
                return 200, raw
            except (KeyError, ValueError, OSError, TypeError):
                return 503, {"error": "report_integrity"}
        return 405, {"error": "method_denied"}

    def app(env, start_response):
        try:
            code, value = dispatch(env)
        except OverflowError:
            code, value = 429, {"error": "queue_full"}
        except (TypeError, ValueError, KeyError, RecursionError):
            code, value = 400, {"error": "invalid_request"}
        except (OSError, sqlite3.Error):
            code, value = 503, {"error": "storage_unavailable"}
        headers = [("Content-Type", "application/json"), ("Cache-Control", "no-store"),
                   ("X-Content-Type-Options", "nosniff")]
        if isinstance(value, bytes):
            payload = value
            headers.append(("X-Report-SHA256", hashlib.sha256(payload).hexdigest()))
        else:
            payload = json.dumps(value, allow_nan=False).encode()
        headers.append(("Content-Length", str(len(payload))))
        start_response(f"{code} {HTTPStatus(code).phrase}", headers)
        return [payload]

    return app
