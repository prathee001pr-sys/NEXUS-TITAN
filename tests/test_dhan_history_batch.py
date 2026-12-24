from datetime import datetime,timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch,Mock
from nexus_titan.data import dhan_history_batch as b
from nexus_titan.data.dhan_history_archive import archive_index
from nexus_titan.data.kite_readonly import IST
from test_dhan_intelligence import NOW,sample,profile

class BatchTests(TestCase):
    def test_audit_roundtrip(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        p=sample(start);p["open"]=[Decimal(str(v)+".0") for v in p["open"]]
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            archive_index(root,"NIFTY",p,start,NOW)
            archive_index(root,"NIFTY",p,start-timedelta(days=1),NOW)
            x=b.audit(root)
            self.assertEqual(x["status"],"PASS")
            self.assertEqual(x["symbols"]["NIFTY"]["unique_rows"],2)
            self.assertEqual(x["symbols"]["NIFTY"]["duplicates"],2)
            p["open"][0]=Decimal("99")
            archive_index(root,"NIFTY",p,start-timedelta(days=2),NOW)
            self.assertEqual(b.audit(root)["status"],"CONFLICT")
    def test_tamper(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            x=archive_index(root,"NIFTY",sample(start),start,NOW)
            (root/x["archive_file"]).write_bytes(b"{}")
            with self.assertRaises(Exception):b.audit(root)
    def test_permissions(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            x=archive_index(root,"NIFTY",sample(start),start,NOW)
            (root/x["archive_file"]).chmod(0o644)
            with self.assertRaises(Exception):b.audit(root)
    def test_no_auth(self):
        with patch.object(b,"_read") as read:
            with self.assertRaises(Exception):b.expand("/none","123","token")
            read.assert_not_called()
    def test_expand(self):
        start=(NOW-timedelta(days=7)).replace(hour=0)
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            archive_index(root,"NIFTY",sample(start),start,NOW)
            def post(route,client,token,body):
                self.assertEqual(route,"intraday")
                a=datetime.fromisoformat(body["fromDate"]).replace(tzinfo=IST)
                z=datetime.fromisoformat(body["toDate"]).replace(tzinfo=IST)
                self.assertEqual(z-a,timedelta(days=28))
                return sample(a)
            with patch.object(b,"_read",return_value=profile()),patch.object(b,"_post",side_effect=post) as p:
                out=b.expand(root,"123","token",authorized=True,clock=lambda:NOW,pause=Mock())
                self.assertEqual(p.call_count,6)
                self.assertEqual(out["status"],"PASS")
                self.assertEqual(out["after"]["files"],7)
    def test_rate_stop(self):
        from nexus_titan.data.dhan_intelligence import Denied
        start=(NOW-timedelta(days=7)).replace(hour=0)
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            archive_index(root,"NIFTY",sample(start),start,NOW)
            with patch.object(b,"_read",return_value=profile()),patch.object(b,"_post",side_effect=Denied("HTTP_429")) as p:
                out=b.expand(root,"123","token",authorized=True,clock=lambda:NOW,pause=Mock())
                self.assertEqual(p.call_count,1)
                self.assertEqual(out["status"],"INCOMPLETE_OR_CONFLICT")
