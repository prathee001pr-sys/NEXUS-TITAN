"""Local F&O operator manifests shared by the intake and quote replay."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path

from nexus_titan.data.bounded_source import read_bounded_regular_file


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate manifest key")
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError("nonfinite manifest constant")


def _finite_float(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("nonfinite manifest number")
    return value


def parse_manifest_bytes(raw: bytes) -> dict:
    """Strict bounded manifest parser shared by disk readers and bundle writers."""
    if type(raw) is not bytes or not 1 <= len(raw) <= 128 * 1024:
        raise ValueError("manifest byte budget exceeded")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields,
                          parse_constant=_invalid_constant, parse_float=_finite_float)
    except RecursionError as exc:
        raise ValueError("manifest nesting budget exceeded") from exc
    if type(data) is not dict:
        raise ValueError("manifest must be a JSON object")
    return data


def read_manifest(path: Path) -> tuple[dict, str]:
    raw = read_bounded_regular_file(path, 128 * 1024)
    return parse_manifest_bytes(raw), hashlib.sha256(raw).hexdigest()


def require_fields(obj, required, optional=()):
    if type(obj) is not dict or not set(required) <= obj.keys() or obj.keys() - set(required) - set(optional):
        raise ValueError("missing or unknown manifest fields")


def iso_date(raw) -> date:
    if type(raw) is not str or len(raw) != 10:
        raise ValueError("explicit ISO date required")
    value = date.fromisoformat(raw)
    if value.isoformat() != raw:
        raise ValueError("canonical YYYY-MM-DD required")
    return value


def aware_time(raw) -> datetime:
    if type(raw) is not str or not 1 <= len(raw) <= 48:
        raise ValueError("bounded timezone-aware ISO time required")
    value = datetime.fromisoformat(raw)
    if value.utcoffset() is None:
        raise ValueError("timezone-aware ISO time required")
    return value
