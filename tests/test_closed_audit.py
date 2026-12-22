from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from nexus_titan.operations.closed_audit import audit_closed
from nexus_titan.operations.kite_supervisor import GuardedPortfolio
from test_dhan_readonly import exercise, START
from test_kite_portfolio import MASTER


def replay(path, mode):
    master = MASTER.replace(b"BANKNIFTY", b"NIFTY").replace(b"2026-12-31,100,", b"2026-12-29,24000,")
    timeline = exercise(path, mode)
    book = GuardedPortfolio(path, master, START.date(), 100000)
    if book.snapshot() != timeline[-1]:
        raise AssertionError("Restart mismatch")
    return book.report()


class Reconcile(TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as d:
            cls.books = [replay(Path(d)/mode, mode) for mode in ("manual", "timeout")]

    def setUp(self):
        self.book = deepcopy(self.books[0])

    def reject(self):
        self.assertRaises(ValueError, audit_closed, self.book, 100000)

    def test_both_stops(self):
        for book in self.books:
            out = audit_closed(book, 100000)
            self.assertEqual((out["trades"], out["exits"]), (2, 3))

    def test_duplicate(self):
        self.book["closed"].append(self.book["closed"][0])
        self.reject()

    def test_fee(self):
        self.book["closed"][0]["fees"] = "0"
        self.reject()

    def test_missing_exit(self):
        self.book["closed"][0]["fills"].pop()
        self.reject()

    def test_early_fill(self):
        t = self.book["closed"][0]
        t["fills"][0]["at"] = t["opened"]
        self.reject()

    def test_bool_qty(self):
        self.book["closed"][0]["fills"][0]["units"] = True
        self.reject()

    def test_bad_price(self):
        self.book["closed"][0]["fills"][0]["price"] = "NaN"
        self.reject()

    def test_cash(self):
        self.book["cash"] = "100000"
        self.reject()

    def test_unsafe(self):
        for field in ("live_trading_authorized", "paper_order_authorized",
                      "strategy_promotion_authorized", "broker_orders_transmitted"):
            self.assertRaises(ValueError, audit_closed, dict(self.book, **{field:True}), 100000)

    def test_not_flat(self):
        self.book["positions"] = {"X":1}
        self.reject()

    def test_pnl(self):
        self.book["realized"] = "0"
        self.reject()
