from datetime import date
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from nexus_titan.data import dhan_recovery as r
from test_dhan_readonly import CSV, START, at, packet, quotes

BANK = CSV.replace(b"NIFTY", b"BANKNIFTY").replace(b"24000", b"63000").replace(
    b"101,", b"201,").replace(b"102,", b"202,")
MASTER = CSV + BANK.split(b"\n", 1)[1]


def rest(n, base=100):
    rows = quotes()
    data = rows["data"]["NSE_FNO"]
    for i in (1, 2):
        item = data.pop(str(100+i))
        item.update(last_trade_time=at(n).strftime("%Y-%m-%d %H:%M:%S"), volume=100+n)
        data[str(base+i)] = item
    return rows


def frames(n, base=100):
    return [packet(base+i, n+t) for t in (1, 2) for i in (1, 2)]


class Discovery(TestCase):
    def select(self, raw=MASTER, symbol="NIFTY", spot=24001):
        return r.nearest(raw, START.date(), symbol, spot)

    def test_nifty(self):
        self.assertEqual(self.select().ids, (101, 102))

    def test_bank(self):
        self.assertEqual(self.select(symbol="BANKNIFTY", spot=62990).ids, (201, 202))

    def test_wrong_reference(self):
        self.assertRaises(ValueError, self.select, spot=63000)

    def test_expired(self):
        self.assertRaises(ValueError, self.select, CSV.replace(b"2026-12-29", b"2026-12-15"))

    def test_duplicate(self):
        self.assertRaises(ValueError, self.select, CSV + CSV.split(b"\n", 1)[1])

    def test_earliest(self):
        early = CSV.split(b"\n", 1)[1].replace(b"2026-12-29", b"2026-12-22")
        self.assertEqual(self.select(CSV+early).expiry, date(2026, 12, 22))

    def test_missing_pe(self):
        self.assertRaises(ValueError, self.select, CSV.rsplit(b"\n", 2)[0])


class Observation(TestCase):
    def setUp(self):
        self.profile = dict(dhanClientId="123", tokenValidity="22/12/2026 09:00",
                            dataPlan="Active", dataValidity="2027-01-01")
        self.windows = [frames(0), frames(4)]
        self.responses = [rest(0), rest(4)]
        self.stamps = [2, 2, 6]
        self.ref = {"NIFTY": 24000}
        self.sockets = []
        self.t = 2

    def observe(self, auth=True):
        def read(route, *args):
            if route == "master":
                return MASTER
            if route == "profile":
                return self.profile
            self.t = self.stamps.pop(0)
            return self.responses.pop(0)

        def connect(*args):
            ws = Mock()
            ws.recv.side_effect = self.windows.pop(0)
            self.sockets.append(ws)
            return ws

        with patch.object(r.feed, "_read", side_effect=read) as request, \
             patch.object(r.feed, "_socket", side_effect=connect):
            self.request = request
            result = r.observe("123", "private.fixture", self.ref, authorized=auth,
                               clock=lambda: at(self.t), pause=lambda n: None)
        for ws in self.sockets:
            ws.close.assert_called_once()
        self.assertFalse(any(result[k] for k in result if k.endswith("_authorized")))
        self.assertEqual(result["broker_orders_transmitted"], 0)
        self.assertNotIn("private", json.dumps(result))
        return result

    def test_both(self):
        self.stamps = [2, 6, 10, 14]
        self.ref["BANKNIFTY"] = 63000
        self.responses += [rest(8, 200), rest(12, 200)]
        self.windows += [frames(8, 200), frames(12, 200)]
        out = self.observe()
        self.assertEqual(out["status"], "OBSERVED")
        self.assertEqual([p["updates"] for p in out["pairs"]], [[2, 2], [2, 2]])
        self.assertEqual(len(self.sockets), 4)
        for ws in self.sockets:
            self.assertEqual(json.loads(ws.send.call_args.args[0])["RequestCode"], 21)

    def test_single(self):
        self.stamps = [2, 6]
        self.assertTrue(self.observe()["pairs"][0]["reconnect_verified"])

    def test_retry(self):
        self.windows.insert(0, [TimeoutError()])
        self.responses.insert(0, rest(0))
        self.assertEqual(self.observe()["pairs"][0]["retries"], 1)

    def test_retry_limit(self):
        self.stamps = [2, 6]
        self.windows = [[TimeoutError()], [ConnectionResetError()]]
        self.assertEqual(self.observe()["stage"], "NIFTY_STREAM")
        self.assertEqual(len(self.sockets), 2)

    def test_no_consent(self):
        self.assertEqual(self.observe(1)["stage"], "CONSENT")
        self.request.assert_not_called()

    def test_invalid_symbol(self):
        self.ref = {"bad": 1234}
        self.assertEqual(self.observe()["stage"], "INPUT")
        self.request.assert_not_called()

    def test_market_closed(self):
        self.t = 20000
        self.assertEqual(self.observe()["stage"], "MARKET_WINDOW")
        self.request.assert_not_called()

    def test_inactive(self):
        self.profile["dataPlan"] = "Inactive"
        self.assertEqual(self.observe()["stage"], "PROFILE")
        self.assertFalse(self.sockets)

    def test_stale(self):
        self.stamps = [8]
        self.assertEqual(self.observe()["stage"], "NIFTY_REST")

    def test_regressed_baseline(self):
        self.responses[1] = rest(1)
        self.assertEqual(self.observe()["stage"], "NIFTY_REST")

    def test_no_reuse(self):
        self.stamps = [2, 6]
        self.windows[1] = frames(0)
        self.assertEqual(self.observe()["stage"], "NIFTY_RECONNECT")

    def test_duplicate(self):
        self.windows[0] = frames(0)[:2]*1024
        self.assertEqual(self.observe()["stage"], "NIFTY_STREAM")

    def test_missing_leg(self):
        self.windows[0] = [packet(101, 1), packet(101, 2), ValueError("private.fixture")]
        self.assertEqual(self.observe()["status"], "BLOCKED")

    def test_wrong_token(self):
        self.windows[0] = [packet(201, 1)]
        self.assertEqual(self.observe()["stage"], "NIFTY_STREAM")

    def test_reconnect_timeout(self):
        self.stamps = [2, 155]
        self.assertEqual(self.observe()["status"], "BLOCKED")

    def test_redacted(self):
        self.windows[0] = [ValueError("private.fixture")]
        self.assertEqual(self.observe()["pairs"], [])

    def test_partial_stream_cannot_rewind_after_timeout(self):
        self.windows.insert(0, [packet(101, 1), TimeoutError()])
        self.responses.insert(0, rest(0))
        self.stamps = [2, 2, 6]
        self.assertEqual(self.observe()["stage"], "NIFTY_REST")
        self.assertEqual(len(self.sockets), 1)

    def test_partial_reconnect_cannot_rewind_volume(self):
        self.windows.insert(1, [packet(102, 5), ConnectionResetError()])
        self.responses.append(rest(5))
        self.responses[-1]["data"]["NSE_FNO"]["102"]["volume"] = 104
        self.stamps = [2, 6, 6]
        self.assertEqual(self.observe()["stage"], "NIFTY_REST")
        self.assertEqual(len(self.sockets), 2)

    def test_partial_retry_requires_two_new_updates(self):
        self.windows = [[packet(101, 1), TimeoutError()], frames(2), frames(6)]
        self.responses = [rest(0), rest(2), rest(6)]
        self.stamps = [2, 4, 8]
        row = self.observe()["pairs"][0]
        self.assertEqual(row["updates"], [2, 2])
        self.assertEqual(row["retries"], 1)

    def test_spread_cost(self):
        self.stamps = [2, 6]
        row = self.observe()["pairs"][0]
        self.assertEqual(row["diagnostic"], dict(ask_paise=200100, bid_paise=199900,
                         gross_paise=-200, lot_per_leg=10, fees_included=False))

    def test_reprice_uses_exit_bid(self):
        self.stamps = [2, 6]
        self.windows[1][-1] = packet(102, 6, price=101)
        self.assertEqual(self.observe()["pairs"][0]["diagnostic"]["gross_paise"], 800)

    def test_stale_gap_before_fresh_pair(self):
        pair = r.nearest(MASTER, START.date(), "NIFTY", 24000)
        baseline = r.feed.rest(rest(0), pair, at(0))
        ws = Mock()
        ws.recv.side_effect = frames(4)
        with self.assertRaises(ValueError):
            r._window(ws, pair, baseline, iter([at(0), at(6), at(6), at(6), at(6)]).__next__)
        self.assertEqual(ws.recv.call_count, 1)

    def test_failure_second_index_blocks_overall(self):
        self.ref["BANKNIFTY"] = 63000
        self.responses.append(rest(8, 200))
        self.stamps = [2, 6, 10]
        self.windows.append([packet(101, 9)])
        report = self.observe()
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["stage"], "BANKNIFTY_STREAM")
        self.assertEqual(len(report["pairs"]), 1)

    def test_blocked_quote_reasons(self):
        for label, edit in [
            ("STALE_TRADE", lambda x: x.update(last_trade_time="2026-12-21 09:59:50")),
            ("TRADE_TIME_FORMAT", lambda x: x.update(last_trade_time="private.fixture")),
            ("TRADE_DATE", lambda x: x.update(last_trade_time="2026-12-20 10:00:00")),
            ("FUTURE_TRADE", lambda x: x.update(last_trade_time="2026-12-21 10:00:03")),
            ("PAIR_TIME_SKEW", lambda x: x.update(last_trade_time="2026-12-21 09:59:57")),
            ("EMPTY_BOOK", lambda x: x["depth"].update(buy=[])),
            ("INSUFFICIENT_SIZE", lambda x: x.update(volume=0)),
            ("SIZE_FORMAT", lambda x: x.update(volume=True)),
            ("PRICE_OR_SESSION", lambda x: x.update(last_price=-1)),
            ("QUOTE_SCHEMA", lambda x: x.pop("last_price")),
        ]:
            with self.subTest(label=label):
                self.setUp()
                edit(self.responses[0]["data"]["NSE_FNO"]["101"])
                result = self.observe()
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["reason"], label)
                self.assertEqual(result["attempt"], 1)
                self.assertFalse(self.sockets)

    def test_http_status_no_payload(self):
        with patch.object(r.feed, "HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            for status in (401, 403, 429, 500):
                response.status = status
                with self.assertRaises(r.feed.QuoteDenied) as err:
                    r.feed._read("quote", "123", "private.fixture", (101, 102))
                self.assertEqual(err.exception.public_label(), "HTTP_" + str(status))
                response.read.assert_not_called()

    def test_sanitized_reason(self):
        self.assertEqual(r.feed.QuoteDenied("private.fixture").public_label(), "QUOTE_RESPONSE")

    def test_no_diagnostic_after_success(self):
        self.stamps = [2, 6]
        report = self.observe()
        self.assertEqual(report["status"], "OBSERVED")
        self.assertNotIn("reason", report)
        self.assertNotIn("attempt", report)

    def test_second_snapshot_reason(self):
        self.stamps = [2, 6]
        self.responses[1] = rest(1)
        report = self.observe()
        self.assertEqual(report["reason"], "TIME_REGRESSION")
        self.assertEqual(report["attempt"], 2)

    def test_slash_dates_both_indices_and_reconnect(self):
        self.stamps = [2, 6, 10, 14]
        self.ref["BANKNIFTY"] = 63000
        self.responses += [rest(8, 200), rest(12, 200)]
        self.windows += [frames(8, 200), frames(12, 200)]
        for n, snapshot in enumerate(self.responses):
            for row in snapshot["data"]["NSE_FNO"].values():
                row["last_trade_time"] = at(n*4).strftime("%d/%m/%Y %H:%M:%S")
        report = self.observe()
        self.assertEqual(report["status"], "OBSERVED")
        self.assertEqual(len(report["pairs"]), 2)

    def test_slash_date_still_checks_age(self):
        self.stamps = [6]
        self.responses[0]["data"]["NSE_FNO"]["101"]["last_trade_time"] = "21/12/2026 10:00:00"
        self.assertEqual(self.observe()["reason"], "STALE_TRADE")

    def test_epoch_sentinel_rejected(self):
        self.responses[0]["data"]["NSE_FNO"]["101"]["last_trade_time"] = "01/01/1980 00:00:00"
        self.assertEqual(self.observe()["reason"], "TRADE_DATE")

    def test_invalid_slash_dates_block(self):
        for value in ("31/02/2026 10:00:00", "12/21/2026 10:00:00", "21/12/2026 10:00:00Z", None, 0):
            with self.subTest(value=value):
                self.setUp()
                self.responses[0]["data"]["NSE_FNO"]["101"]["last_trade_time"] = value
                self.assertEqual(self.observe()["reason"], "TRADE_TIME_FORMAT")
                self.assertFalse(self.sockets)

    def test_slash_date_preserves_skew_guard(self):
        self.responses[0]["data"]["NSE_FNO"]["102"]["last_trade_time"] = "21/12/2026 09:59:57"
        self.assertEqual(self.observe()["reason"], "PAIR_TIME_SKEW")

    def test_server_disconnect_codes(self):
        import struct
        for code in range(805, 811):
            self.setUp()
            self.windows[0] = [struct.pack("<BHBIH", 50, 10, 0, 0, code)]
            out = self.observe()
            self.assertEqual(out["status"], "BLOCKED")
            expected = "DISCONNECT_" + str(code) if code < 810 else "DISCONNECT"
            self.assertEqual(out["stream"]["reason"], expected)

    def test_header_metadata_no_raw_packet(self):
        self.windows[0] = [packet(101, 1) + b"private.fixture"]
        info = self.observe()["stream"]
        self.assertEqual(info["reason"], "LENGTH_MISMATCH")
        self.assertEqual(info["declared"], 162)
        self.assertEqual(info["code"], 8)

    def test_unsafe_exception_label_filtered(self):
        self.windows[0] = [r.feed.StreamDenied("private.fixture")]
        self.assertEqual(self.observe()["stream"]["reason"], "RECEIVE")

    def test_size_block(self):
        self.windows[0] = [packet(101, 1, qty=1)]
        self.assertEqual(self.observe()["stream"]["reason"], "INSUFFICIENT_SIZE")

    def test_reconnect_detail(self):
        self.stamps = [2, 6]
        self.windows[1] = [packet(101, 5), packet(102, 3)]
        info = self.observe()["stream"]
        self.assertEqual(info["updates"], [1, 0])
        self.assertEqual(info["attempt"], 2)
        self.assertEqual(info["reason"], "TIME_REGRESSION")

    def test_text_payload_blocked(self):
        self.windows[0] = ["private.fixture"]
        self.assertEqual(self.observe()["stream"]["reason"], "NON_BINARY")

    def test_socket_status_filtered(self):
        class BadStatus(Exception):
            status_code = 403
        module = Mock()
        module.isEnabledForTrace.return_value = False
        module.WebSocketBadStatusException = BadStatus
        module.create_connection.side_effect = BadStatus("private.fixture")
        with patch.dict("sys.modules", websocket=module):
            with self.assertRaisesRegex(r.feed.StreamDenied, "^HANDSHAKE_403$"):
                r.feed._socket("123", "private.fixture")

    def test_timeout_metadata(self):
        self.stamps = [2, 6]
        self.windows = [[TimeoutError()], [TimeoutError()]]
        info = self.observe()["stream"]
        self.assertEqual(info["attempt"], 2)
        self.assertEqual(info["reason"], "RECEIVE_TIMEOUT")

    def test_success_clears_stream_diagnostics(self):
        self.stamps = [2, 6]
        out = self.observe()
        self.assertEqual(out["status"], "OBSERVED")
        self.assertNotIn("stream", out)

    def test_oi_interleaved_on_both_connections_and_indices(self):
        from struct import pack
        self.stamps = [2, 6, 10, 14]
        self.ref["BANKNIFTY"] = 63000
        self.responses += [rest(8, 200), rest(12, 200)]
        self.windows += [frames(8, 200), frames(12, 200)]
        for index, window in enumerate(self.windows):
            base = 100 if index < 2 else 200
            window.insert(1, pack("<BHBII", 5, 12, 2, base+1, 9600))
            window.insert(3, pack("<BHBII", 5, 12, 2, base+2, 0))
        report = self.observe()
        self.assertEqual(report["status"], "OBSERVED")
        self.assertEqual([p["updates"] for p in report["pairs"]], [[2, 2], [2, 2]])

    def test_oi_never_substitutes_for_missing_leg(self):
        from struct import pack
        self.windows[0] = [packet(101, 1), pack("<BHBII", 5, 12, 2, 102, 15),
                           packet(101, 2), pack("<BHBII", 5, 12, 2, 102, 30)] + [
                           pack("<BHBII", 5, 12, 2, 102, 50)] * 1020
        out = self.observe()
        self.assertEqual(out["status"], "BLOCKED")
        self.assertEqual(out["stream"]["reason"], "INCOMPLETE_WINDOW")
        self.assertEqual(out["stream"]["updates"], [2, 0])

    def test_oi_header_validation(self):
        from struct import pack
        for raw, reason in [
            (pack("<BHBII", 5, 12, 1, 101, 2), "SEGMENT"),
            (pack("<BHBII", 5, 12, 2, 999, 2), "CONTRACT"),
            (pack("<BHBII", 5, 16, 2, 101, 2), "LENGTH_MISMATCH"),
            (pack("<BHBII", 5, 11, 2, 101, 2)[:-1], "UNEXPECTED_PACKET"),
            (pack("<BHBII", 7, 12, 2, 101, 2), "UNEXPECTED_PACKET"),
        ]:
            with self.subTest(reason=reason):
                self.setUp()
                self.windows[0] = [raw]
                out = self.observe()
                self.assertEqual(out["status"], "BLOCKED")
                self.assertEqual(out["stream"]["reason"], reason)

    def test_oi_cannot_reset_pair_gap(self):
        from struct import pack
        pair = r.nearest(MASTER, START.date(), "NIFTY", 24000)
        baseline = r.feed.rest(rest(0), pair, at(0))
        ws = Mock()
        ws.recv.return_value = pack("<BHBII", 5, 12, 2, 101, 123)
        diag = {}
        with self.assertRaises(ValueError):
            r._window(ws, pair, baseline, iter([at(0), at(4), at(6)]).__next__, diag)
        self.assertEqual(diag["reason"], "PAIR_GAP")
        self.assertEqual(baseline, r.feed.rest(rest(0), pair, at(0)))
