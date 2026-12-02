"""Bounded local regular-file reads for offline market data; no vendor authentication."""
import os
import stat
from pathlib import Path


def read_bounded_regular_file(path: Path, max_bytes: int) -> bytes:
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("Invalid read byte budget")
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("Missing, linked or non-regular source file")
    if before.st_size > max_bytes:
        raise ValueError("Source exceeds byte budget")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    def identity(s):
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or identity(opened) != identity(before):
            raise ValueError("Source changed before read")
        remaining = opened.st_size
        data = bytearray()
        while remaining:
            chunk = os.read(fd, min(remaining, 65536))
            if not chunk:
                raise ValueError("Source truncated during read")
            data.extend(chunk)
            remaining -= len(chunk)
        if os.read(fd, 1):
            raise ValueError("Source exceeds declared size during read")
        if identity(os.fstat(fd)) != identity(opened) or identity(path.lstat()) != identity(opened):
            raise ValueError("Source changed during read")
        return bytes(data)
    finally:
        os.close(fd)
