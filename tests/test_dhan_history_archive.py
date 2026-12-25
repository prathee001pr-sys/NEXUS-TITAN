from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from hashlib import sha256
import json
from test_dhan_intelligence import NOW,sample
from nexus_titan.data.dhan_history_archive import archive_index
from nexus_titan.data.dhan_intelligence import Denied

class ArchiveTests(TestCase):
    def test_archive(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        data=sample(start);data["secret"]="token"
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            out=archive_index(root,"NIFTY",data,start,NOW)
            path=root/out["archive_file"]
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            raw=path.read_bytes()
            self.assertEqual(sha256(raw).hexdigest(),out["archive_sha256"])
            self.assertNotIn(b"token",raw)
            self.assertEqual(json.loads(raw)["arrays"]["close"],data["close"])
            self.assertEqual(out,archive_index(root,"NIFTY",data,start,NOW))
            self.assertEqual(len(list(root.iterdir())),1)
            path.write_bytes(b"bad")
            with self.assertRaises(Exception):archive_index(root,"NIFTY",data,start,NOW)
            self.assertEqual(path.read_bytes(),b"bad")
    def test_invalid(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            with self.assertRaises(Exception):archive_index(root,"NIFTY",{},start,NOW)
            self.assertFalse(root.exists())
    def test_symlink(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            root.symlink_to(d,target_is_directory=True)
            with self.assertRaises(Exception):archive_index(root,"NIFTY",sample(start),start,NOW)
    def test_permission(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        with TemporaryDirectory() as d:
            root=Path(d)/"history";root.mkdir(mode=0o700)
            # mkdir applies the process umask; force the intentionally unsafe fixture.
            root.chmod(0o755)
            self.assertEqual(root.stat().st_mode & 0o777,0o755)
            with self.assertRaisesRegex(Denied,"ARCHIVE_FAILED"):
                archive_index(root,"NIFTY",sample(start),start,NOW)
            self.assertEqual(list(root.iterdir()),[])

    def test_epoch_decimal_canonical_archive(self):
        from decimal import Decimal
        start=(NOW-timedelta(days=7)).replace(hour=0)
        data=sample(start)
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            first=archive_index(root,"NIFTY",data,start,NOW)
            data["timestamp"]=[Decimal(str(v)+".0") for v in data["timestamp"]]
            second=archive_index(root,"NIFTY",data,start,NOW)
            self.assertEqual(first,second)
            self.assertTrue(all(type(v) is int for v in json.loads((root/first["archive_file"]).read_bytes())["arrays"]["timestamp"]))
