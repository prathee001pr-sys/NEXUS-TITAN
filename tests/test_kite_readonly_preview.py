import gzip
import hashlib
import json
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch, MagicMock

from nexus_titan.data.kite_readonly import (
    IST, KiteReadOnlyClient, MarketDataDenied, login_url, session_checksum,
    parse_instruments, parse_quotes,
)
from nexus_titan.operations.kite_paper_preview import preview_option_fill

DAY = date(2026, 12, 18)
NOW = datetime(2026, 12, 18, 10, 0, 3, tzinfo=IST)
KEY = "NFO:TESTCE"
CSV = (b"instrument_token,tradingsymbol,name,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"
       b"101,TESTCE,TEST,2026-12-31,100,0.05,10,CE,NFO-OPT,NFO\n"
       b"102,TESTPE,TEST,2026-12-31,100,0.05,10,PE,NFO-OPT,NFO\n"
       b"103,TESTFUT,TEST,2026-12-31,0,0.05,20,FUT,NFO-FUT,NFO\n")


def payload(**changes):
    row = dict(instrument_token=101, timestamp="2026-12-18 10:00:02",
               depth={"buy": [{"price": 99.95, "quantity": 30}],
                      "sell": [{"price": 100.05, "quantity": 25}]})
    row.update(changes)
    return json.dumps({"status": "success", "data": {KEY: row}}).encode()


class Tests(unittest.TestCase):
    def setUp(self):
        self.snapshot = parse_instruments(CSV, DAY, synthetic=True)
        self.quote, = parse_quotes(payload(), self.snapshot, [KEY], received=NOW)

    def preview(self, **changes):
        args = dict(side="BUY", units=30, decision_time=NOW-timedelta(seconds=3), review_time=NOW)
        args.update(changes)
        return preview_option_fill(self.quote, **args)

    def test_mapping_and_digest(self):
        self.assertEqual(self.snapshot.sha256, hashlib.sha256(CSV).hexdigest())
        self.assertEqual([c.kind for c in self.snapshot.contracts], ["CE", "PE", "FUT"])
        self.assertEqual(self.snapshot.resolve(KEY).lot_size, 10)
        self.assertEqual(self.quote.payload_sha256, hashlib.sha256(payload()).hexdigest())

    def test_duplicate_token(self):
        with self.assertRaises(MarketDataDenied):
            parse_instruments(CSV.replace(b"102,TESTPE", b"101,TESTPE"), DAY, synthetic=True)

    def test_expired_master(self):
        with self.assertRaises(MarketDataDenied):
            parse_instruments(CSV, date(2027, 1, 1), synthetic=True)

    def test_stale_future_and_wrong_token(self):
        for change in ({"timestamp": "2026-12-18 09:59:55"},
                       {"timestamp": "2026-12-18 10:00:04"}, {"instrument_token": 102}):
            with self.subTest(change=change), self.assertRaises(MarketDataDenied):
                parse_quotes(payload(**change), self.snapshot, [KEY], received=NOW)

    def test_missing_wrong_day(self):
        with self.assertRaises(MarketDataDenied):
            parse_quotes(payload(), self.snapshot, ["NFO:TESTPE"], received=NOW)
        with self.assertRaises(MarketDataDenied):
            parse_quotes(payload(), self.snapshot, [KEY], received=NOW+timedelta(days=1))

    def test_crossed_and_off_tick(self):
        for ask in (99.95, 100.02):
            with self.assertRaises(MarketDataDenied):
                parse_quotes(payload(depth={"buy":[{"price":99.95,"quantity":30}],
                                             "sell":[{"price":ask,"quantity":25}]}),
                             self.snapshot, [KEY], received=NOW)

    def test_partial_and_cost(self):
        p = self.preview(slippage_bps=1)
        self.assertEqual((p.status, p.units, p.remaining), ("PARTIAL",20,10))
        self.assertEqual(p.estimated_price, Decimal("100.10"))
        self.assertGreater(p.indicative_cost, 0)
        self.assertFalse(p.paper_order_authorized)
        self.assertEqual(p.broker_orders_transmitted,0)

    def test_sell_preview_not_authorization(self):
        p = self.preview(side="SELL",units=20)
        self.assertEqual((p.status,p.estimated_price),("FILLED",Decimal("99.95")))
        self.assertFalse(p.paper_order_authorized)

    def test_limit_and_lots(self):
        self.assertEqual(self.preview(limit_price="100.00").units,0)
        for args in ({"units":11},{"units":True},{"limit_price":"100.02"},{"slippage_bps":101}):
            with self.assertRaises(MarketDataDenied):
                self.preview(**args)

    def test_same_time_future_and_live_denied(self):
        with self.assertRaises(MarketDataDenied):
            self.preview(decision_time=self.quote.source_time)
        with self.assertRaises(MarketDataDenied):
            self.preview(review_time=NOW+timedelta(seconds=10))
        self.quote = replace(self.quote, synthetic=False)
        with self.assertRaises(MarketDataDenied):
            self.preview()

    def test_no_depth(self):
        self.quote = replace(self.quote, ask_qty=9)
        self.assertEqual(self.preview().units,0)

    def test_disabled_client_and_endpoint(self):
        with patch("nexus_titan.data.kite_readonly.build_opener") as opener:
            with self.assertRaises(MarketDataDenied):
                KiteReadOnlyClient("fake","fixture")._get("/quote")
            with self.assertRaises(MarketDataDenied):
                KiteReadOnlyClient("fake","fixture",True)._get("/orders")
            opener.assert_not_called()

    def test_get_only_transport_and_gzip(self):
        client = KiteReadOnlyClient("fake","fixture",True)
        response = MagicMock()
        response.status = 200
        response.geturl.return_value = "https://api.kite.trade/instruments/NFO"
        response.headers = {"Content-Encoding": "gzip"}
        response.read.return_value = gzip.compress(CSV)
        with patch("nexus_titan.data.kite_readonly.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value = response
            self.assertEqual(client._get("/instruments/NFO"), CSV)
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.get_method(), "GET")
            self.assertEqual(request.get_header("Authorization"), "token fake:fixture")
            with self.assertRaises(MarketDataDenied):
                client._get("/instruments/NFO")
            self.assertEqual(opener.return_value.open.call_count,1)

    def test_login_helper(self):
        self.assertEqual(session_checksum("one","two","three"),hashlib.sha256(b"onetwothree").hexdigest())
        self.assertIn("redirect_params=state%3Dfixture",login_url("fake","fixture"))
        self.assertNotIn("fixture",repr(KiteReadOnlyClient("fake","fixture")))

    def test_duplicate_json(self):
        with self.assertRaises(MarketDataDenied):
            parse_quotes(b'{"status":"success","status":"success","data":{}}',self.snapshot,[KEY],received=NOW)

if __name__ == "__main__":
    unittest.main()
