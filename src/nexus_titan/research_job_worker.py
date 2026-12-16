"""Research-only worker; trusted local handlers must be wired by the host."""
import hashlib
import json
from pathlib import Path

from .research_job_queue import KINDS

def enforce_research(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key.endswith("_authorized") and item is not False:
                raise ValueError("Research boundary violation")
            if key == "broker_orders_transmitted" and (type(item) is not int or item != 0):
                raise ValueError("Unexpected order transmission")
            enforce_research(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            enforce_research(item)


class ResearchWorker:
    def __init__(self, queue, datasets, handlers, report_store=None):
        self.queue = queue
        self.report_store = report_store
        self.datasets = {key: Path(value).resolve(strict=True) for key, value in datasets.items()}
        self.handlers = dict(handlers)
        if not set(self.handlers) <= KINDS or not all(callable(h) for h in self.handlers.values()):
            raise ValueError("Invalid research handler registry")

    def run_once(self, lease_seconds=300, *, matching_only=False):
        job = self.queue.claim(lease_seconds, datasets=self.datasets if matching_only else None,
                               kinds=self.handlers if matching_only else None)
        if job is None:
            return None
        try:
            path = self.datasets[job["dataset"]]
            handler = self.handlers[job["kind"]]
            if not path.is_file():
                raise ValueError("Dataset unavailable")
            before = self._digest(path)
            if job["pin"] is not None and job["pin"] != before:
                raise ValueError("Pinned input mismatch")
            report = handler(path)
            if not isinstance(report, dict) or report.get("source_sha256", before) != before:
                raise ValueError("Report source mismatch")
            enforce_research(report)
            if self._digest(path) != before:
                raise ValueError("Dataset changed")
            result = {
                "dataset_sha256": before,
                "research_only": True,
                "live_trading_authorized": False,
                "paper_order_authorized": False,
            }
            if self.report_store is not None:
                reference = self.report_store.put(report)
                result["report_ref"] = reference
                result["report_sha256"] = reference["sha256"]
            else:
                payload = json.dumps(report, sort_keys=True, allow_nan=False).encode()
                result.update(report=report, report_sha256=hashlib.sha256(payload).hexdigest())
            accepted = self.queue.finish(job["id"], job["lease"], result, success=True)
        except Exception:
            # Do not expose paths, credentials or exception text to remote clients.
            accepted = self.queue.finish(job["id"], job["lease"], {"error": "RESEARCH_JOB_FAILED"}, success=False)
        return {"id": job["id"], "result_committed": accepted}

    def report_for(self, job_id):
        status = self.queue.status(job_id)
        if not status or status["state"] != "succeeded":
            raise ValueError("No successful report")
        result = status["result"]
        digest = result["report_sha256"]
        if result["report_ref"]["sha256"] != digest:
            raise ValueError("Inconsistent reference")
        report = self.report_store.get(digest)
        enforce_research(report)
        source = result["dataset_sha256"]
        if status["pin"] not in (None, source) or report.get("source_sha256") != source:
            raise ValueError("Mismatched report source")
        return report

    @staticmethod
    def _digest(path):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
