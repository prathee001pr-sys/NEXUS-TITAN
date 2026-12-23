from unittest import TestCase
from test_dhan_session_watch import sample
from nexus_titan.operations import dhan_portfolio as p


class Portfolios(TestCase):
    def replay(self, count=24, pause=0, silent=0, loss=0, decay=0, fast=False):
        sim=p.s.Simulation()
        replay=p.Replay()
        for i in range(1,count+1):
            if pause==i:
                sim.pause()
                replay.event(None,sim.summary("PAUSED_RECONNECT"))
            snap=sample(i,second=2*i+(7 if silent and i>=silent else 0))
            q=snap["rows"]["NIFTY_CE"]
            if fast and i>=7:
                q.update(bid=10000+i*300,ask=10010+i*300)
            if i==decay:
                q["buy_qty"]=20
            if i==loss:
                q.update(bid=100,ask=110)
            row=sim.step(snap)
            replay.event(snap,row)
            if sim.halted:
                break
        return replay

    def test_replacement_entry(self):
        a=self.replay(fast=True).accounts
        self.assertEqual(a["reference"].trades[0][0],4)
        self.assertGreater(a["joint"].trades[0][0],4)
        self.assertGreater(a["joint"].missing,0)
        self.assertEqual(a["joint"].trades[0][1]-a["joint"].trades[0][0],8)

    def test_cooldown(self):
        a=self.replay(58).accounts
        self.assertEqual(a["early"].trades[1][0],37)
        self.assertEqual(a["reference"].trades[1][0],39)

    def test_limit(self):
        self.assertEqual(len(self.replay(210).accounts["reference"].trades),5)

    def test_gap(self):
        for kw in (dict(silent=5),dict(pause=5)):
            a=self.replay(**kw).accounts
            self.assertEqual(a["adaptive"].trades[0][1],5)

    def test_cancel(self):
        a=self.replay(pause=4).accounts
        self.assertEqual(a["reference"].trades[0][0],7)

    def test_decay_next_only(self):
        a=self.replay(decay=5).accounts
        self.assertEqual(a["adaptive"].trades[0][1],6)

    def test_stress(self):
        a=self.replay().accounts
        self.assertLess(a["reference_stress"].cash,a["reference"].cash)

    def test_loss(self):
        a=self.replay(loss=5).accounts
        self.assertTrue(a["reference"].halted)
        self.assertFalse(a["joint"].halted)

    def test_open_excluded(self):
        a=self.replay(8).accounts["adaptive"].result()
        self.assertIsNone(a["net"])
        self.assertFalse(a["valid"])

    def test_no_trade_mean(self):
        a=self.replay().accounts["joint"].result()
        self.assertEqual(a["closed"],0)
        self.assertIsNone(a["mean_paise"])

    def test_mismatch(self):
        sim=p.s.Simulation()
        snap=sample(1)
        with self.assertRaises(ValueError):
            p.Replay().event(snap,dict(sim.step(snap),fees=1))

    def test_history(self):
        def day(n):
            return dict(portfolios={k:v.result() for k,v in self.replay(n).accounts.items()})
        h=p.summary([day(8),day(24)])
        self.assertEqual((h["common"],h["excluded"]),(1,1))
        self.assertFalse(h["promotion"])
        self.assertEqual(h["totals"]["reference"]["trades"],1)
