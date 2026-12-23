from unittest import TestCase
from nexus_titan.operations import dhan_study as d
from test_dhan_session_watch import sample


class StudyTests(TestCase):
    def play(self,n=12,pause=None,late=False,decay=False,loss=False):
        sim=d.s.Simulation()
        study=d.Study()
        for i in range(1,n+1):
            if i==pause:
                sim.pause()
                study.event(None,sim.summary("PAUSED_RECONNECT"))
            x=sample(i,second=2*i+(7 if late and i>=6 else 0))
            if decay and i==5:
                x["rows"]["NIFTY_CE"]["buy_qty"]=20
            if loss and i==5:
                x=sample(i,(),base=100)
            row=sim.step(x)
            study.event(x,row)
            if sim.halted:
                break
        return study.finish(row)

    def test_reference(self):
        p=self.play()["paired"]
        self.assertEqual(p["four"]["trial"],p["four"]["base"])
        self.assertEqual(p["eight"]["pairs"],1)
        self.assertLess(p["two"]["trial"],p["eight"]["trial"])

    def test_short_history(self):
        row=self.play()["entries"][0]
        self.assertEqual(row["regime"],"UNKNOWN")
        self.assertIsNone(row["alternatives"]["combined"])
        self.assertEqual(row["alternatives"]["cost"],0)

    def test_no_future_entry_leakage(self):
        a,b=self.play(),self.play(loss=True)
        for name in ("regime","cost_paise","filters","change_paise"):
            self.assertEqual(a["entries"][0][name],b["entries"][0][name])

    def test_loss_boundary(self):
        p=self.play(loss=True)["paired"]
        self.assertEqual(p["eight"]["trial"],p["four"]["base"])

    def test_gap_missing(self):
        a=self.play(pause=6)
        self.assertEqual(a["resumed"],1)
        self.assertEqual(a["paired"]["four"]["pairs"],0)
        self.assertEqual(a["paired"]["eight"]["excluded"],1)

    def test_silent(self):
        self.assertEqual(self.play(late=True)["paired"]["two"]["pairs"],0)

    def test_partial(self):
        a=self.play(n=8)["paired"]
        self.assertEqual(a["four"]["pairs"],1)
        self.assertEqual(a["eight"]["pairs"],0)

    def test_lagged_sale(self):
        a=self.play(decay=True)["paired"]
        self.assertEqual(a["adaptive"]["trial"],a["two"]["trial"])
        self.assertNotEqual(a["adaptive"]["trial"],a["four"]["trial"])

    def test_no_trades(self):
        a=self.play(n=2)
        self.assertFalse(a["promotion"] or a["weights_changed"])
        self.assertFalse(a["entries"])

    def test_no_cross_pause(self):
        a=self.play(pause=9)["paired"]
        self.assertEqual(a["eight"]["pairs"],0)
        self.assertEqual(a["four"]["pairs"],1)
