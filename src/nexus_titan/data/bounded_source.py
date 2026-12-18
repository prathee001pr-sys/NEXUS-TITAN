"""Bounded local regular-file reads for offline market data; no vendor authentication."""
import io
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


def iter_flat_parquet_rows(raw, columns, *, max_rows, max_decoded_bytes):
    """Read a pinned in-memory table without accepting external column chunks."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    with pq.ParquetFile(io.BytesIO(raw), thrift_string_size_limit=1_000_000,
                        thrift_container_size_limit=100_000) as table:
        meta = table.metadata
        schema = table.schema_arrow
        if (meta.num_rows > max_rows or meta.num_row_groups > 1000
                or len(schema.names) != len(columns) or set(schema.names) != set(columns)
                or meta.num_columns != len(columns)):
            raise ValueError("Parquet schema or row count outside source budget")
        for field in schema:
            kind = field.type.value_type if pa.types.is_dictionary(field.type) else field.type
            if not any(check(kind) for check in (
                pa.types.is_string, pa.types.is_large_string, pa.types.is_integer,
                pa.types.is_floating, pa.types.is_decimal, pa.types.is_timestamp, pa.types.is_date,
            )):
                raise ValueError("Expected flat scalar Parquet columns")
        metadata_bytes = 0
        for index in range(meta.num_row_groups):
            group = meta.row_group(index)
            metadata_bytes += group.total_byte_size
            if metadata_bytes > max_decoded_bytes or any(
                group.column(i).file_path for i in range(group.num_columns)
            ):
                raise ValueError("Parquet contains external chunks or exceeds decoded budget")
        decoded_bytes = 0
        for batch in table.iter_batches(batch_size=4096, columns=list(columns), use_threads=False):
            decoded_bytes += batch.nbytes
            if decoded_bytes > max_decoded_bytes:
                raise ValueError("Parquet exceeds decoded batch budget")
            yield from batch.to_pylist()
