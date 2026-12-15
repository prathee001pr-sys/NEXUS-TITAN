"""Research-only worker; trusted local handlers must be wired by the host."""
import hashlib
import json
from pathlib import Path

from .research_job_queue import KINDS

class ResearchWorker:
    def __init__(self, queue, datasets, handlers, report_store=None):
        self.queue = queue
        self.report_store = report_store
        self.datasets = {key: Path(value).resolve(strict=True) for key, value in datasets.items()}
        self.handlers = dict(handlers)
        if not set(self.handlers) <= KINDS or not all(callable(h) for h in self.handlers.values()):
            raise ValueError("Invalid research handler registry")

    def run_once(self, lease_seconds=300):
        job = self.queue.claim(lease_seconds)
        if job is None:
            return None
        try:
            path = self.datasets[job["dataset"]]
            handler = self.handlers[job["kind"]]
            if not path.is_file():
                raise ValueError("Dataset unavailable")
            before = self._digest(path)
            report = handler(path)
            if self._digest(path) != before:
                raise ValueError("Dataset changed")
            payload = json.dumps(report, sort_keys=True, allow_nan=False).encode()
            result = {
                "dataset_sha256": before,
                "report_sha256": hashlib.sha256(payload).hexdigest(),
                "report": report,
                "research_only": True,
                "live_trading_authorized": False,
                "paper_order_authorized": False,
            }
            if self.report_store is not None:
                reference = self.report_store.put(report)
                result.pop("report")
                result["report_ref"] = reference
                result["report_sha256"] = reference["sha256"]
            accepted = self.queue.finish(job["id"], job["lease"], result, success=True)
        except Exception:
            # Do not expose paths, credentials or exception text to remote clients.
            accepted = self.queue.finish(job["id"], job["lease"], {"error": "RESEARCH_JOB_FAILED"}, success=False)
        return {"id": job["id"], "result_committed": accepted}

    @staticmethod
    def _digest(path):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
