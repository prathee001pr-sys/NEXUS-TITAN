"""Synthetic risk controls, causal inputs and recovery."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
import tempfile
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from nexus_titan.data.kite_readonly import MarketDataDenied
from nexus_titan.operations import kite_portfolio_lab as lab
from nexus_titan.operations.kite_timeframes import align, errors


class Frames(TestCase):
    def setUp(self):
        self.master, self.samples, _ = lab.fixture(0)
        self.now = self.samples[0].received
        self.rows = lab.context("NIFTY", self.samples[0])

    def read(self, rows):
        return align("NIFTY", self.now, rows)

    def test_completed_only(self):
        r = self.read(self.rows)
        self.assertEqual(r["signals"], {"1":"UP","5":"UP","15":"UP"})
        later = self.now + timedelta(minutes=1)
        future = replace(self.rows[-1], end=later, received=later, paise=1)
        self.assertEqual(r, self.read(self.rows + (future,)))
        self.assertEqual(r, align("NIFTY", self.now.astimezone(timezone.utc), self.rows))

    def test_invalid_bars(self):
        last = self.rows[-1]
        for rows in (self.rows[:-1], self.rows+(last,), self.rows[:-3]+self.rows[-2:],
                     self.rows[:-1]+(replace(last, received=self.now+timedelta(seconds=1)),),
                     self.rows[:-1]+(replace(last, symbol="BANKNIFTY"),),
                     self.rows[:-1]+(replace(last, paise=True),)):
            with self.assertRaises(MarketDataDenied):
                self.read(rows)

    def test_no_early_signal(self):
        with self.assertRaises(MarketDataDenied):
            align("NIFTY", self.now-timedelta(minutes=20), self.rows)

    def test_mixed(self):
        rows = self.rows[:-1]+(replace(self.rows[-1], paise=9998),)
        self.assertEqual(self.read(rows)["direction"], "MIXED")
        result = self.run_sim(minute_closes=rows)
        self.assertEqual(result["portfolio"]["closed"], [])
        self.assertGreater(errors(result["history"])["timeframe_hold"], 0)

    def run_sim(self, i=0, **kwargs):
        master, samples, _ = lab.fixture(i)
        return lab.review_chain(master, samples, capital=20000, regime_filter=True,
                                close_from=6, **kwargs)["body"]

    def test_cancel_queued(self):
        body = self.run_sim(halt_at=4)
        self.assertEqual(body["history"][4]["result"], "HALTED")
        self.assertFalse(body["portfolio"]["closed"])

    def test_drain_and_retry(self):
        body = self.run_sim(14, halt_at=6)
        self.assertEqual([e["result"] for e in body["history"][6:]],
                         ["NO_FILL","CLOSED","CLOSED","HALTED"])
        self.assertFalse(body["portfolio"]["positions"])

    def test_budget_veto(self):
        body = self.run_sim(loss_budget=1)
        self.assertEqual(body["history"][4]["result"], "BUDGET_VETO")
        self.assertFalse(body["portfolio"]["closed"])

    def test_controls_require_strict_types(self):
        for args in (dict(halt_at=True), dict(loss_budget=False), dict(loss_budget=-1)):
            with self.assertRaises(MarketDataDenied):
                self.run_sim(**args)

    def test_error_attribution(self):
        votes = dict(spot="SELL", paired_premiums="BUY")
        h = [dict(spot=1, decision=dict(votes=votes, status="HOLD")), dict(spot=2)]
        self.assertEqual(errors(h), {"spot/ALL/wrong_way":1, "paired_premiums/ALL/correct":1,
                                     "disagreement":1})
        self.assertFalse(errors(h[:1]))


class Capital(TestCase):
    def test_scale_down(self):
        self.assertEqual([lab.allocation(20000,D(20000),D(20000),i)["lots"]
                          for i in range(4)], [3,1,1,0])

    def test_limits(self):
        for cash, peak in ((19400,20000),(20000,23000),(19450,20000)):
            self.assertFalse(lab.allocation(20000,D(cash),D(peak),0)["lots"])

    def test_carry_reset(self):
        prior = lab.window(0,20000,None)["policies"]
        second = lab.window(1,20000,prior)["policies"]
        reset = lab.window(16,20000,prior)["policies"]
        for name in lab.NAMES:
            self.assertEqual(D(prior[name]["cash"])+D(second[name]["net"]),D(second[name]["cash"]))
            self.assertEqual(D(reset[name]["cash"])-D(reset[name]["net"]),20000)

    def test_holdout_cannot_rerank(self):
        def row(values):
            return dict(policies={k:dict(net=str(n),closed=1,fees="0",peak="100",cash="99",
                                          lots=1,events=[],diagnostics={})
                                  for k,n in zip(lab.NAMES,values)})
        fit = [row([1,2,3])]*48
        first = lab.rank(fit)
        final = lab.rank(fit+[row([100,1,-1])]*48)
        self.assertEqual([x["name"] for x in first],[x["name"] for x in final])
        self.assertEqual(final[0]["status"],"REJECTED")
        self.assertEqual(final[-1]["status"],"REVIEW_ONLY")
        self.assertTrue(all(x["status"]=="PENDING" for x in first))

    def test_insufficient(self):
        idle = lab.window(0,100,None)
        for score in lab.rank([idle]*96):
            self.assertIn("HOLDOUT_SPARSE",score["blockers"])


class Recovery(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"campaign"
        lab.initialize(self.root)
        self.initial = self.cmd("status")

    def cmd(self, action, **kw):
        return lab.command(self.root,action,**kw)

    def start(self):
        return self.cmd("resume", expected_tip=self.initial["tip"])

    def test_pause_pin(self):
        self.assertEqual(self.cmd("step"),self.initial)
        self.start()
        paused = self.cmd("pause")
        with self.assertRaises(MarketDataDenied):
            self.start()
        self.assertEqual(self.cmd("step"),paused)
        self.cmd("resume",expected_tip=paused["tip"])
        self.assertEqual(self.cmd("step")["completed"],1)

    def test_stop_during_computation(self):
        self.start()
        real = lab.window
        def stop(*args):
            self.cmd("halt")
            return real(*args)
        with patch.object(lab,"window",side_effect=stop):
            r = self.cmd("step")
        self.assertEqual((r["completed"],r["state"]),(0,"HALTED"))
        with self.assertRaises(MarketDataDenied):
            self.cmd("resume",expected_tip=r["tip"])

    def test_concurrent_step(self):
        self.start()
        barrier = Barrier(2,timeout=10)
        real = lab.window
        def wait(*args):
            barrier.wait()
            return real(*args)
        with patch.object(lab,"window",side_effect=wait), ThreadPoolExecutor(2) as pool:
            self.assertEqual([x["completed"] for x in pool.map(self.cmd,["step"]*2)],[1,1])

    def test_failed_calculation(self):
        active = self.start()
        with patch.object(lab,"window",side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.cmd("step")
        self.assertEqual(self.cmd("status"),active)

    def test_stale_export(self):
        self.start()
        with patch.object(lab,"write",side_effect=OSError), self.assertRaises(OSError):
            self.cmd("step")
        r = self.cmd("status")
        self.assertEqual(r["completed"],1)
        self.assertFalse(any(r[k] for k in ("paper_order_authorized","live_trading_authorized",
                         "strategy_activation_authorized","broker_orders_transmitted")))

    def test_tamper(self):
        self.start()
        with lab.transaction(self.root) as db:
            db.execute("DELETE FROM journal WHERE seq=2")
        with self.assertRaises(MarketDataDenied):
            self.cmd("step")
