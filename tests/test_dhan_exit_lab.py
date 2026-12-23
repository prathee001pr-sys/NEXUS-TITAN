from unittest import TestCase
from test_dhan_session_watch import sample
from nexus_titan.operations import dhan_portfolio as p


class ExitLab(TestCase):
    def play(self, prices=(), pause=None, n=22):
        sim=p.s.Simulation()
        r=p.Replay()
        for i in range(1,n+1):
            if i==pause:
                sim.pause()
                r.event(None,sim.summary("PAUSED_RECONNECT"))
            x=sample(i)
            if 0<=i-5<len(prices):
                bid=prices[i-5]
                x["rows"]["NIFTY_CE"].update(bid=bid,ask=bid+10)
            row=sim.step(x)
            r.event(x,row)
            if sim.halted:
                break
        return p.lab.classify(r.accounts)

    def test_loss_floor_next(self):
        a=self.play([9900,9800])["volatility"]["paths"][0]
        self.assertEqual((a["reason"],a["exit"]),("VOL",6))
        self.assertEqual(a["band"],600)

    def test_protection_does_not_guarantee_profit(self):
        t=self.play([11000,10400,10200])["breakeven"]["paths"][0]
        self.assertEqual(t["reason"],"BE")
        self.assertGreater(t["mfe"],0)
        self.assertLess(t["net"],0)

    def test_trail(self):
        t=self.play([11000,10900,10850])["trail"]["paths"][0]
        self.assertEqual((t["reason"],t["exit"]),("TRAIL",7))
        self.assertGreater(t["mfe"],t["net"])

    def test_reversal(self):
        t=self.play([10110,10100,10090])["reversal"]["paths"][0]
        self.assertEqual((t["reason"],t["exit"]),("REV",7))

    def test_gap_priority(self):
        t=self.play([9900,10000],pause=6)["protect"]["paths"][0]
        self.assertEqual(t["reason"],"GAP")

    def test_loss_priority(self):
        t=self.play([100])["protect"]
        self.assertTrue(t["halted"])
        self.assertEqual(t["paths"][0]["reason"],"LOSS")

    def test_no_trade(self):
        t=self.play()["flat"]
        self.assertEqual((t["fees"],t["net"],t["mean_paise"]),(0,0,None))

    def test_extremes(self):
        for r in self.play().values():
            for t in r["paths"]:
                self.assertLessEqual(t["mae"],min(0,t["net"]))
                self.assertGreaterEqual(t["mfe"],max(0,t["net"]))

    def test_reference_not_new(self):
        rows=self.play(n=80)
        self.assertEqual(rows["reference"]["other"],0)
        self.assertGreater(rows["early"]["other"],0)

    def test_missing_score(self):
        self.assertIsNone(self.play()["reference"]["paths"][0]["score"])

    def test_band_frozen(self):
        for series in ([12000],[9900]):
            self.assertEqual(self.play(series)["protect"]["paths"][0]["band"],600)

    def test_open(self):
        self.assertFalse(self.play(n=8)["hold8"]["valid"])
