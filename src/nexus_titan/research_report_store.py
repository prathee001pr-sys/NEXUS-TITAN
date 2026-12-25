"""Content-addressed research artifacts in a trusted, private local directory."""
import fcntl
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from nexus_titan.data.bounded_source import read_bounded_regular_file


class ResearchReportStore:
    def __init__(self, root, max_bytes=16 * 1024 * 1024, *, total_bytes=512 * 1024 * 1024):
        if any(type(n) is not int or n <= 0 for n in (max_bytes, total_bytes)):
            raise ValueError("Invalid report limit")
        self.root = Path(root).resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.total_bytes = total_bytes

    def put(self, report):
        payload = json.dumps(report, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
        if len(payload) > self.max_bytes:
            raise ValueError("Report too large")
        digest = hashlib.sha256(payload).hexdigest()
        target = self.root / (digest + ".json")
        ref = {"sha256": digest, "bytes": len(payload)}
        # Serialize the space check and publication across local Linux workers.
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            if target.exists() or target.is_symlink():
                self.get(digest)
                return ref
            used = sum(p.lstat().st_size for p in self.root.iterdir())
            if used + len(payload) > self.total_bytes:
                raise ValueError("Research storage quota exceeded")
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as stream:
                pending = Path(stream.name)
                try:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                    stream.close()
                    os.link(pending, target)
                finally:
                    pending.unlink(missing_ok=True)
            os.fsync(directory)
            return ref
        finally:
            os.close(directory)

    def get(self, digest):
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Invalid report identity")
        payload = read_bounded_regular_file(self.root / (digest + ".json"), self.max_bytes)
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("Report integrity failure")
        return json.loads(payload)
