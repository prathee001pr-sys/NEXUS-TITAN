"""Read-only index history expansion and independent archive audit."""
from collections import Counter
from datetime import datetime, time, timedelta
from decimal import Decimal as D
from hashlib import sha256
import json
import os
import re
import stat
from time import monotonic,sleep

from nexus_titan.data.dhan_intelligence import INDEX, OHLC, _post, _read, _expiry, candles, reason, require, Denied
from nexus_titan.data.dhan_history_archive import archive_index
from nexus_titan.data.kite_readonly import IST, _aware, _pairs

MAX_FILES=128
MAX_ROWS=150000
NAME=re.compile(r"(NIFTY|BANKNIFTY)-([0-9a-f]{64})\.json")
META={"version","provider","symbol","security_id","segment","requested_start","requested_end","summary","arrays","research_only"}


def decode_record(raw, name):
    match=NAME.fullmatch(name)
    require(match is not None and sha256(raw).hexdigest()==match[2])
    record=json.loads(raw,object_pairs_hook=_pairs,parse_float=D)
    symbol=match[1]
    require(type(record) is dict and set(record)==META)
    require(type(record["version"]) is int and record["version"]==1 and record["provider"]=="DHAN"
            and record["symbol"]==symbol and type(record["security_id"]) is int
            and record["security_id"]==INDEX[symbol] and record["segment"]=="IDX_I"
            and record["research_only"] is True)
    start,end=(datetime.fromisoformat(record[k]) for k in ("requested_start","requested_end"))
    require(start.utcoffset()==end.utcoffset()==timedelta(hours=5,minutes=30)
            and timedelta(0)<end-start<=timedelta(days=90))
    data=record["arrays"]
    base=set(OHLC+("timestamp",))
    require(type(data) is dict and set(data) in (base,base|{"volume"}))
    require(all(type(v) is list for v in data.values()))
    require(all(type(t) is int for t in data["timestamp"]))
    # Archive v1 encoded Decimal values as exact decimal strings.
    normalized={}
    for field,values in data.items():
        normalized[field]=[]
        for value in values:
            if field!="timestamp" and type(value) is str:
                require(len(value)<=64 and re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d{1,3})?",value))
                value=D(value)
            normalized[field].append(value)
    summary=candles(normalized,start,end,interval=1)
    require(summary==record["summary"])
    return symbol,normalized


def load_archive(root):
    """Read one verified archive snapshot and return aggregate audit and rows."""
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        st=os.fstat(fd)
        require(st.st_uid==os.getuid() and stat.S_IMODE(st.st_mode)==0o700)
        names=sorted(os.listdir(fd))
        require(0<len(names)<=MAX_FILES and all(NAME.fullmatch(n) for n in names))
        books={s:{} for s in INDEX}
        duplicates=Counter()
        conflicts=Counter()
        total=0
        for name in names:
            r=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
            with os.fdopen(r,"rb") as f:
                st=os.fstat(f.fileno())
                require(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and stat.S_IMODE(st.st_mode)==0o600
                        and 0<st.st_size<=8_000_000)
                raw=f.read(8_000_001)
                require(len(raw)==st.st_size)
            symbol,data=decode_record(raw,name)
            total+=len(data["timestamp"])
            require(total<=MAX_ROWS)
            for i,stamp in enumerate(data["timestamp"]):
                row=tuple(data[k][i] for k in OHLC)+(data["volume"][i] if "volume" in data else None,)
                if stamp in books[symbol]:
                    if books[symbol][stamp]==row:
                        duplicates[symbol]+=1
                    else:
                        conflicts[symbol]+=1
                else:
                    books[symbol][stamp]=row
        report={}
        for symbol,rows in books.items():
            counts=Counter(datetime.fromtimestamp(t,IST).date() for t in rows)
            report[symbol]=dict(unique_rows=len(rows),full_375_minute_days=sum(n==375 for n in counts.values()),
                                observed_days=len(counts),duplicates=duplicates[symbol],
                                conflicts=conflicts[symbol],
                                first=datetime.fromtimestamp(min(rows),IST).isoformat() if rows else None,
                                last=datetime.fromtimestamp(max(rows),IST).isoformat() if rows else None)
        result=dict(status="PASS" if not sum(conflicts.values()) else "CONFLICT",files=len(names),rows=total,
                    symbols=report,broker_orders=0,research_only=True)
        return result,books,sha256("\n".join(names).encode()).hexdigest()
    finally:
        os.close(fd)


def audit(root):
    """Return aggregate audit only; existing CLI contract unchanged."""
    return load_archive(root)[0]


def expand(root,client,token,*,authorized=False,clock=lambda:datetime.now(IST),pause=sleep):
    """Six paced requests: 84 completed calendar days in three 28-day windows."""
    require(authorized is True and type(client) is str and re.fullmatch(r"[0-9]{1,24}",client)
            and type(token) is str and re.fullmatch(r"[A-Za-z0-9._~-]{1,4096}",token))
    before=audit(root)
    require(before["status"]=="PASS")
    require(before["files"]<=MAX_FILES-6 and before["rows"]<=MAX_ROWS-6*12000)
    now=_aware(clock())
    until=_expiry(_read("profile",client,token),client,now)
    end=datetime.combine(now.date(),time(),IST)
    results=[]
    last=None
    stop=False
    for window in range(3,0,-1):
        start=end-timedelta(days=28*window)
        finish=start+timedelta(days=28)
        for symbol,ident in INDEX.items():
            if stop:
                break
            if last is not None:
                pause(max(0,3.2-(monotonic()-last)))
            current=_aware(clock())
            if not now<=current<until or current.date()!=now.date():
                stop=True
                break
            body=dict(securityId=str(ident),exchangeSegment="IDX_I",instrument="INDEX",interval=1,oi=False,
                      fromDate=start.strftime("%Y-%m-%d %H:%M:%S"),toDate=finish.strftime("%Y-%m-%d %H:%M:%S"))
            entry=dict(symbol=symbol,start=start.date().isoformat(),end_exclusive=finish.date().isoformat())
            last=monotonic()
            try:
                payload=_post("intraday",client,token,body)
                summary=candles(payload,start,finish,interval=1)
                entry.update(status="PASS_SCHEMA",rows=summary["rows"],full_days=summary["full_375_minute_days"],
                             **archive_index(root,symbol,payload,start,finish))
            except Exception as exc:
                entry.update(status="UNVERIFIED",reason=reason(exc))
                if isinstance(exc,Denied) and str(exc) in ("HTTP_401","HTTP_403","HTTP_429"):
                    stop=True
                # A write failure or schema disagreement should not trigger retries.
            results.append(entry)
        if stop:
            break
    after=audit(root)
    return dict(status="PASS" if len(results)==6 and all(r["status"]=="PASS_SCHEMA" for r in results)
                and after["status"]=="PASS" else "INCOMPLETE_OR_CONFLICT",
                results=results,after=after,broker_orders=0,research_only=True)
