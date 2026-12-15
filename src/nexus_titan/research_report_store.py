"""Local immutable research artifacts; access control belongs to the host."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

class ResearchReportStore:
    def __init__(self, root, max_bytes=16 * 1024 * 1024):
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("Invalid report limit")
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.max_bytes = max_bytes

    def put(self, report):
        payload = json.dumps(report, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
        if len(payload) > self.max_bytes:
            raise ValueError("Report too large")
        digest = hashlib.sha256(payload).hexdigest()
        target = self.root / (digest + ".json")
        with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as stream:
            pending = Path(stream.name)
            try:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(pending, target)
            finally:
                pending.unlink(missing_ok=True)
        return {"sha256": digest, "bytes": len(payload)}

    def get(self, digest):
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Invalid report identity")
        with (self.root / (digest + ".json")).open("rb") as stream:
            payload = stream.read(self.max_bytes + 1)
        if len(payload) > self.max_bytes or hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("Report integrity failure")
        return json.loads(payload)
