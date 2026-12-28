from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import fcntl

from nexus_titan.operations import dhan_signal340 as r
from test_dhan_session_watch import sample, w, at


def segment(n=10,base=10000):
    sim=r.s.Simulation()
    out=[]
    for i in range(1,n+1):
        snap=sample(i,base=base)
        out.append((snap,sim.step(snap)))
    return out


class Signal(TestCase):
    def test_cost_arithmetic(self):
        rows=segment()
        a=rows[3][0]["rows"]["NIFTY_CE"]
        b=rows[7][0]["rows"]["NIFTY_CE"]
        x=r.mark(a,b)
        self.assertEqual(x["net"],x["movement"]-x["spread"]-x["slip"]-x["fees"])
        self.assertLess(r.mark(a,b,r.STRESS)["net"],x["net"])

    def test_next_quote_entry_and_four_later_exit(self):
        rows=segment()
        status,x=r.outcome(rows,2,"NIFTY_CE")
        self.assertEqual(status,"LABELLED")
        self.assertEqual(x["net"],r.mark(rows[3][0]["rows"]["NIFTY_CE"],rows[7][0]["rows"]["NIFTY_CE"])["net"])

    def test_no_same_quote_fill(self):
        status,x=r.outcome(segment(3),2,"NIFTY_CE")
        self.assertEqual((status,x),("MISSING_ENTRY",None))

    def test_missing_exit(self):
        status,x=r.outcome(segment(7),2,"NIFTY_CE")
        self.assertEqual((status,x),("MISSING_EXIT",None))

    def test_decision_uses_only_past(self):
        rows=segment()
        old=[x[0] for x in rows[:3]]
        first=r.calls(old,"NIFTY_CE",rows[2][1]["votes"]["NIFTY_CE"])
        rows[7][0]["rows"]["NIFTY_CE"]["bid"]+=1000
        self.assertEqual(first,r.calls(old,"NIFTY_CE",rows[2][1]["votes"]["NIFTY_CE"]))
        self.assertTrue(first[0]["candidate"])
        self.assertFalse(first[0]["cost_candidate"])
        self.assertEqual(first[1],"RISING")

    def test_quote_veto(self):
        rows=segment()
        rows[3][0]["rows"]["NIFTY_CE"]["ask"]+=1000
        self.assertEqual(r.outcome(rows,2,"NIFTY_CE"),("QUOTE_VETO",None))

    def test_risk_veto(self):
        rows=segment()
        with patch.object(r.s,"MAX_DEBIT",1):
            self.assertEqual(r.outcome(rows,2,"NIFTY_CE"),("RISK_VETO",None))

    def test_entry_cutoff(self):
        rows=segment()
        rows[3][0]["received"]=at(0).replace(hour=15,minute=20).isoformat()
        self.assertEqual(r.outcome(rows,2,"NIFTY_CE"),("ENTRY_CUTOFF",None))

    def test_exit_cutoff(self):
        rows=segment()
        rows[7][0]["received"]=at(0).replace(hour=15,minute=24).isoformat()
        self.assertEqual(r.outcome(rows,2,"NIFTY_CE"),("EXIT_CUTOFF",None))

    def test_missing_not_zero_returns(self):
        x=r.metric()
        r.score(x,True,"MISSING_EXIT",None)
        y=r.summarize(x)
        self.assertIsNone(y["net_paise"])
        self.assertEqual(y["unlabelled"]["MISSING_EXIT"],1)

    def test_noncall_not_counted_as_loss(self):
        x=r.metric()
        r.score(x,False,"LABELLED",dict(net=-100,stress_net=-110,fees=10))
        y=r.summarize(x)
        self.assertEqual(y["opportunities"],1)
        self.assertEqual(y["calls"],0)
        self.assertEqual(y["losses"],0)

    def test_all_roles_same_opportunities(self):
        rows=segment()
        roles={k:r.metric() for k in r.ROLES}
        regimes={k:{i:r.metric() for i in r.ROLES} for k in r.REGIMES}
        legs={k:{i:r.metric() for i in r.ROLES} for k in r.s.book.LEGS}
        r.scan(rows,roles,regimes,legs)
        self.assertEqual({x["opportunities"] for x in roles.values()},{32})
        self.assertEqual(roles["baseline"]["calls"],32)
        self.assertGreater(roles["candidate"]["calls"],0)
        self.assertEqual(sum(x["baseline"]["opportunities"] for x in regimes.values()),32)
        self.assertEqual(sum(x["baseline"]["opportunities"] for x in legs.values()),32)


class Journal(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        (self.root/"owner.lock").touch()
        self.folder=self.root/at(0).date().isoformat()
        self.folder.mkdir()
        (self.root/"latest").write_text(self.folder.name)

    def make(self,gap=False,finish=True):
        j=w.Journal(self.folder)
        for i in range(1,15):
            if gap and i==5:
                j.publish(dict(stage="RECONNECT"))
            j.observe(sample(i))
        if finish:
            j.finish(dict(status="STOPPED",stage="SESSION_END",retries=0))
        else:
            j.db.close()

    def test_audited_partial(self):
        self.make()
        x=r.report(self.root,True)
        self.assertEqual(x["excluded_days"],[])
        self.assertEqual(x["partial"]["days"],1)
        self.assertEqual(x["eligible"]["days"],0)
        self.assertFalse(x["promotion"])
        self.assertEqual(x["broker_orders"],0)
        self.assertIsNone(x["descriptive_final_day"])
        self.assertIn("regimes",x["partial"])
        self.assertGreater(x["partial"]["roles"]["candidate"]["labelled"],0)

    def test_gap_no_cross_segment_label(self):
        self.make(gap=True)
        x=r.report(self.root)
        self.assertEqual(x["days"][0]["segments"],2)
        self.assertGreater(x["partial"]["roles"]["baseline"]["unlabelled"]["MISSING_EXIT"],0)

    def test_interrupted_not_used(self):
        self.make(finish=False)
        x=r.report(self.root)
        self.assertEqual(x["excluded_days"],[self.folder.name])
        self.assertEqual(x["partial"]["days"],0)

    def test_locked_worker_blocks_read(self):
        with (self.root/"owner.lock").open("rb") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                r.report(self.root)

    def test_empty_cohort_unknown_return(self):
        x=r.cohort([])
        self.assertIsNone(x["roles"]["baseline"]["net_paise"])

    def test_no_mutation(self):
        self.make()
        path=self.folder/"events.sqlite"
        before=path.read_bytes()
        r.report(self.root)
        self.assertEqual(path.read_bytes(),before)
