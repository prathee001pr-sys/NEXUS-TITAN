"""Read-only GitHub historical-source inspection, never a trade feed.

Fetch one explicitly pinned public text partition into memory. No Git clone,
credentials, redirects, proxies, data publication or permanent data storage.
Legacy F1/F2 labels are NOT verified contract identifiers. Timestamp meaning,
exchange licensing and missing OI must not be inferred.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import hashlib
import http.client
import io
import re
import ssl
import time

MAX_BYTES = 8 * 1024 * 1024
MAX_ROWS = 100_000
HEX40 = re.compile(r"[0-9a-f]{40}")
PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
NUM = re.compile(r"(?:0|[1-9][0-9]{0,9})(?:\.[0-9]{1,8})?")
INT = re.compile(r"(?:0|[1-9][0-9]{0,12})")


class RemoteHistoryBlocked(ValueError):
    """Source unavailable, altered, unsupported or beyond the audit budget."""


@dataclass(frozen=True, slots=True)
class GitHubTextPartition:
    repository: str
    revision: str
    path: str
    blob_sha1: str
    byte_count: int
    symbol: str

    def __post_init__(self):
        if any(type(x) is not str for x in (self.repository,self.revision,self.path,
                                            self.blob_sha1,self.symbol)):
            raise RemoteHistoryBlocked("Typed source identity required")
        repo=self.repository.split("/")
        parts=self.path.split("/")
        if (len(repo)!=2 or any(not PART.fullmatch(p) for p in repo)
                or not HEX40.fullmatch(self.revision) or not HEX40.fullmatch(self.blob_sha1)
                or not 1<=len(parts)<=12 or len(self.path)>512
                or any(not PART.fullmatch(p) for p in parts)
                or not self.path.endswith((".txt",".csv"))
                or type(self.byte_count) is not int or not 1<=self.byte_count<=MAX_BYTES
                or self.symbol not in ("NIFTY","BANKNIFTY","NIFTY_F1","BANKNIFTY_F1","NIFTY_F2","BANKNIFTY_F2")):
            raise RemoteHistoryBlocked("Invalid pinned historical text partition")

    @property
    def request_path(self):
        return "/"+self.repository+"/"+self.revision+"/"+self.path


def verify_bytes(spec, raw):
    if type(spec) is not GitHubTextPartition:
        raise RemoteHistoryBlocked("Typed source required")
    spec.__post_init__()
    if type(raw) is not bytes or len(raw)!=spec.byte_count:
        raise RemoteHistoryBlocked("Unexpected source byte count")
    blob=hashlib.sha1(b"blob "+str(len(raw)).encode("ascii")+b"\0"+raw).hexdigest()
    if blob!=spec.blob_sha1:
        raise RemoteHistoryBlocked("Pinned Git blob mismatch")
    return hashlib.sha256(raw).hexdigest()


def fetch_pinned_text(spec, *, allow_network=False):
    """Explicit network opt-in; one partition only, HTTPS with normal TLS verification."""
    if allow_network is not True or type(spec) is not GitHubTextPartition:
        raise RemoteHistoryBlocked("Explicit read-only network opt-in required")
    spec.__post_init__()
    deadline=time.monotonic()+45
    conn=http.client.HTTPSConnection("raw.githubusercontent.com",443,timeout=10,
                                     context=ssl.create_default_context())
    try:
        conn.request("GET",spec.request_path,headers={"Accept-Encoding":"identity",
                        "User-Agent":"NEXUS-TITAN-remote-research-audit/1","Connection":"close"})
        with conn.getresponse() as response:
            if response.status!=200 or response.getheader("Content-Encoding","identity")!="identity":
                raise RemoteHistoryBlocked("Remote source rejected; no redirects accepted")
            size=response.getheader("Content-Length")
            if size is not None and size!=str(spec.byte_count):
                raise RemoteHistoryBlocked("Remote content length mismatch")
            raw=bytearray()
            while True:
                if time.monotonic()>deadline:
                    raise RemoteHistoryBlocked("Remote read deadline exceeded")
                chunk=response.read1(min(65536,spec.byte_count+1-len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw)>spec.byte_count:
                    raise RemoteHistoryBlocked("Remote byte budget exceeded")
            if time.monotonic()>deadline:
                raise RemoteHistoryBlocked("Remote read deadline exceeded")
            result=bytes(raw)
            verify_bytes(spec,result)
            return result
    except (OSError,http.client.HTTPException) as exc:
        raise RemoteHistoryBlocked("Remote source unavailable") from exc
    finally:
        conn.close()


def audit_text_partition(spec, raw, *, session_date=None):
    """Check raw legacy OHLC rows without creating point-in-time derivative candles."""
    digest=verify_bytes(spec,raw)
    if session_date is not None and type(session_date) is not date:
        raise RemoteHistoryBlocked("Explicit date filter required")
    previous=None
    count=selected=oi=missing_oi=gaps=with_volume=missing_volume=0
    first=last=None
    all_first=all_last=None
    previous_selected=None
    try:
        reader=csv.reader(io.StringIO(raw.decode("ascii")),strict=True)
        for row in reader:
            count+=1
            if (count>MAX_ROWS or (len(row) not in (8,9)
                    and not (len(row)==7 and spec.symbol in ("NIFTY","BANKNIFTY"))) or row[0]!=spec.symbol
                    or any(len(x)>64 for x in row)
                    or re.fullmatch(r"[0-9]{8}",row[1]) is None
                    or re.fullmatch(r"[0-9]{2}:[0-9]{2}",row[2]) is None
                    or any(NUM.fullmatch(x) is None for x in row[3:7])
                    or (len(row)>=8 and INT.fullmatch(row[7]) is None)
                    or (len(row)==9 and INT.fullmatch(row[8]) is None)):
                raise RemoteHistoryBlocked("Unsupported or malformed legacy row")
            stamp=datetime.strptime(row[1]+row[2],"%Y%m%d%H:%M")
            if previous is not None and stamp<=previous:
                raise RemoteHistoryBlocked("Duplicate or unordered source timestamps")
            previous=stamp
            all_first=all_first or stamp
            all_last=stamp
            op,hi,lo,cl=map(Decimal,row[3:7])
            if not 0<lo<=min(op,cl)<=max(op,cl)<=hi<=Decimal("1000000000"):
                raise RemoteHistoryBlocked("Invalid OHLC price range")
            if session_date is not None and stamp.date()!=session_date:
                continue
            selected+=1
            first=first or stamp
            last=stamp
            if len(row)>=8:
                with_volume+=1
            else:
                missing_volume+=1
            if len(row)==9:
                oi+=1
            else:
                missing_oi+=1
            if previous_selected is not None and stamp.date()==previous_selected.date():
                gaps+=int((stamp-previous_selected)//timedelta(minutes=1))-1
            previous_selected=stamp
    except (UnicodeError,csv.Error,ValueError) as exc:
        if isinstance(exc,RemoteHistoryBlocked):
            raise
        raise RemoteHistoryBlocked("Malformed text partition") from exc
    if not selected:
        raise RemoteHistoryBlocked("No matching source rows")
    return {"schema":"titan.remote-history.text-audit.v1","status":"SOURCE_SHAPE_INSPECTED_ONLY",
            "repository":spec.repository,"revision":spec.revision,"path":spec.path,
            "git_blob_sha1":spec.blob_sha1,"sha256":digest,"bytes":len(raw),
            "symbol":spec.symbol,"source_rows":count,"selected_rows":selected,
            "source_first_label":all_first.isoformat(),"source_last_label":all_last.isoformat(),
            "selected_first_label":first.isoformat(),"selected_last_label":last.isoformat(),
            "within_day_missing_minutes":gaps,"rows_with_oi":oi,"rows_missing_oi":missing_oi,
            "rows_with_volume":with_volume,"rows_missing_volume":missing_volume,
            "volume_semantics_verified":False,
            "timestamp_semantics_verified":False,"timezone_verified":False,
            "contract_expiry_verified":False,"lot_size_verified":False,"license_verified":False,
            "exchange_history_authenticated":False,"complete_market_coverage_verified":False,
            "eligible_for_stage59":False,"realistic_backtest_verified":False,
            "paper_order_authorized":False,"live_trading_authorized":False,
            "broker_orders_transmitted":0}
