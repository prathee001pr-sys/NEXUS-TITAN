"""Private, immutable-by-name research archive of validated index chart arrays."""
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import stat

from nexus_titan.data.dhan_intelligence import candles, chart_data, OHLC, INDEX, Denied, epoch_seconds


def archive_index(root, symbol, payload, start, end):
    if symbol not in INDEX:
        raise Denied("ARCHIVE_FAILED")
    summary = candles(payload,start,end,interval=1)
    data = chart_data(payload)
    fields = OHLC + ("timestamp",)
    if summary["volume_status"] != "NOT_PROVIDED":
        fields += ("volume",)
    def encode(value):
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError
    record=dict(version=1,provider="DHAN",symbol=symbol,security_id=INDEX[symbol],
                segment="IDX_I",requested_start=start.isoformat(),requested_end=end.isoformat(),
                summary=summary, arrays={k:data[k] for k in fields}, research_only=True)
    record["arrays"]["timestamp"]=[epoch_seconds(v) for v in data["timestamp"]]
    raw=json.dumps(record,sort_keys=True,separators=(",",":"),default=encode,allow_nan=False).encode()
    digest=sha256(raw).hexdigest()
    root=Path(root)
    root.mkdir(mode=0o700,exist_ok=True)
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    temporary=None
    name=symbol+"-"+digest+".json"
    try:
        st=os.fstat(fd)
        if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode)!=0o700:
            raise Denied("ARCHIVE_FAILED")
        # Temporary file is never visible under its final digest until fully synced.
        candidate=".tmp-"+secrets.token_hex(16)
        w=os.open(candidate,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
        temporary=candidate
        with os.fdopen(w,"wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(temporary,name,src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
        except FileExistsError:
            r=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
            with os.fdopen(r,"rb") as f:
                st=os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or stat.S_IMODE(st.st_mode)!=0o600 or f.read(len(raw)+1)!=raw:
                    raise Denied("ARCHIVE_FAILED")
        os.fsync(fd)
        return dict(archive_sha256=digest,archive_file=name,archive_bytes=len(raw))
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary,dir_fd=fd)
            except FileNotFoundError:
                pass
        os.close(fd)
