from datetime import date,datetime,time,timedelta
from decimal import Decimal as D
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from nexus_titan.operations import dhan_regime_lab as r
from nexus_titan.data.dhan_history_archive import archive_index
from nexus_titan.data.kite_readonly import IST


def book(n=15,partial=False):
    b={}
    for d in range(n):
        day=date(2026,10,1)+timedelta(days=d)
        first=int(datetime.combine(day,time(9,15),IST).timestamp())
        for i in range(70 if partial and d==n-1 else 375):
            v=D(10000+d+i)
            b[first+60*i]=(v,v,v,v,None)
    return b


class RegimeTests(TestCase):
    def test_past_cutoff(self):
        c=list(map(D,range(1,376)))
        prior=r.direction_features(c,31)
        c[31:]=[D("0.01")]*(375-31)
        self.assertEqual(prior,r.direction_features(c,31))
        self.assertEqual(prior["multi"],1)
        with self.assertRaises(Exception):r.direction_features(c,30)
    def test_grid_and_short(self):
        b=book(2,True)
        good,bad=r.full_days(b)
        self.assertEqual(len(good),1)
        self.assertEqual(bad[0][1],70)
        k=min(b);b[k-60]=b.pop(k)
        self.assertEqual(len(r.full_days(b)[0]),0)
    def test_split(self):
        days=list(r.full_days(book(56))[0])
        s=r.split_days(days)
        self.assertEqual([len(x) for x in s.values()],[33,11,12])
        self.assertLess(s["development"][-1],s["validation"][0])
        self.assertLess(s["validation"][-1],s["holdout"][0])
    def test_fixed_cohort(self):
        b=book(16,True)
        result=r.study({"NIFTY":b,"BANKNIFTY":b})
        self.assertEqual(result["common_complete_days"],15)
        self.assertFalse(result["promotion"])
        h=result["splits"]["holdout"]
        self.assertEqual(h["days"],3)
        expected=3*(375-5-31+1)
        for rule,v in h["scores"]["NIFTY"]["5"].items():
            self.assertEqual(v["opportunities"],expected)
            self.assertEqual(v["calls"],expected)
            self.assertEqual(v["higher_or_lower_correct"],0 if rule=="always_down" else expected)
            self.assertEqual(v["wrong"],expected if rule=="always_down" else 0)
        for horizon in r.HORIZONS:
            self.assertEqual(h["scores"]["NIFTY"][str(horizon)]["multi"]["opportunities"],3*(375-horizon-31+1))
    def test_flat_abstain(self):
        b={k:(D(10),D(10),D(10),D(10),None) for k in book()}
        v=r.study({"NIFTY":b,"BANKNIFTY":b})["splits"]["holdout"]["scores"]["NIFTY"]["15"]["multi"]
        self.assertGreater(v["opportunities"],0)
        self.assertEqual(v["calls"],0)
    def test_insufficient(self):
        with self.assertRaises(Exception):r.study({"NIFTY":book(14),"BANKNIFTY":book(14)})
    def test_integrity_gate(self):
        with patch.object(r,"load_archive",return_value=({"status":"CONFLICT"},{},"x")):
            with self.assertRaises(Exception):r.review("ignored")
    def test_archive_review_end_to_end(self):
        b=book()
        payload={k:[v[i] for v in b.values()] for i,k in enumerate(("open","high","low","close"))}
        payload["timestamp"]=list(b)
        start=datetime.fromtimestamp(min(b),IST).replace(hour=0,minute=0)
        end=datetime.fromtimestamp(max(b),IST).replace(hour=0,minute=0)+timedelta(days=1)
        with TemporaryDirectory() as d:
            root=Path(d)/"history"
            for s in ("NIFTY","BANKNIFTY"):
                archive_index(root,s,payload,start,end)
            x=r.review(root)
            self.assertEqual(x["archive_audit"]["rows"],11250)
            self.assertEqual(x["common_complete_days"],15)
            self.assertEqual(x["broker_orders"],0)
