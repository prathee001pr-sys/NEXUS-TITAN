from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from unittest import TestCase
from unittest.mock import Mock

from nexus_titan.data.kite_preflight import probe_pair
from nexus_titan.data.kite_session import DataSession
from nexus_titan.data.kite_readonly import MarketDataDenied, parse_instruments
from nexus_titan.data.kite_stream import decode_full
from nexus_titan.operations.kite_regime_lab import fixture
from nexus_titan.operations import kite_retest as lab


class Probe(TestCase):
    def setUp(self):
        raw, self.samples, _ = fixture(0)
        self.now = self.samples[0].received
        self.master = parse_instruments(raw, self.now.date(), synthetic=False)
        self.keys = ("NFO:CE100", "NFO:PE100")
        self.session = DataSession("fixture", clock=lambda: self.now)
        login = Mock(key="fixture")
        login.finish.return_value = "not-a-real-token"
        self.session.activate(login, "owner", [], sdk=Mock(), secret="fake",
                              expected_user="test", authorized=True)
        self.client = self.session._client
        self.client.instruments = Mock(return_value=self.master)
        self.rest = tuple(t.quote for t in decode_full(self.samples[0].frame, self.master, self.now)
                          if t.quote.contract.key in self.keys)
        self.client.quotes = Mock(return_value=self.rest)
        self.socket = Mock()
        self.factory = Mock(return_value=self.socket)
        self.socket.recv.side_effect = [self.packet(0), self.packet(1)]
        self.addCleanup(self.session.close)

    def packet(self, i, ids=(2,7)):
        frame = self.samples[i].frame
        return len(ids).to_bytes(2,"big") + b"".join(frame[2+j*186:2+(j+1)*186] for j in ids)

    def probe(self, authorized=True, frames=2):
        def advance(delay):
            self.now += timedelta(seconds=delay)
        return probe_pair(self.session, self.keys, self.factory, authorized=authorized,
                          frames=frames, sleeper=advance)

    def denied(self):
        with self.assertRaises(MarketDataDenied):
            self.probe()
        self.assertFalse(self.client.authorized)
        self.assertFalse(self.client.access_token)

    def test_pair(self):
        result = self.probe()
        self.assertEqual(result["min_updates"], 2)
        self.assertFalse(result["broker_orders_transmitted"])
        self.assertFalse(result["paper_order_authorized"])
        self.assertNotIn("not-a-real-token", str(result))
        self.socket.close.assert_called_once()
        self.assertFalse(self.client.access_token)

    def test_no_grant(self):
        self.assertRaises(MarketDataDenied, self.probe, 1)
        self.client.instruments.assert_not_called()

    def test_different_strikes(self):
        self.keys = ("NFO:CE100","NFO:PE105")
        self.denied()
        self.factory.assert_not_called()

    def test_duplicate(self):
        self.socket.recv.side_effect = [self.packet(0)]*2
        self.denied()

    def test_one_leg(self):
        self.socket.recv.side_effect = [self.packet(i,(2,)) for i in (0,1)]
        self.denied()

    def test_heartbeat(self):
        self.socket.recv.side_effect = [b"\x00"]*2
        self.denied()

    def test_stale(self):
        self.now += timedelta(seconds=5)
        self.denied()
        self.factory.assert_not_called()

    def test_too_thin(self):
        self.client.quotes.return_value = [replace(self.rest[0], bid_qty=1), self.rest[1]]
        self.denied()

    def test_wrong_master(self):
        self.client.quotes.return_value = [replace(self.rest[0],master_sha256="wrong"), self.rest[1]]
        self.denied()

    def test_synthetic(self):
        self.client.instruments.return_value = replace(self.master, synthetic=True)
        self.denied()

    def test_cleanup_redaction(self):
        self.socket.close.side_effect = ValueError("not-a-real-token")
        with self.assertRaisesRegex(MarketDataDenied,"cleanup failed"):
            self.probe()
        self.assertFalse(self.client.access_token)

    def test_transport_error(self):
        self.socket.recv.side_effect = TimeoutError("not-a-real-token")
        self.denied()
        self.socket.close.assert_called_once()

    def test_limit(self):
        self.assertRaises(MarketDataDenied, self.probe, True, 61)
        self.client.instruments.assert_not_called()


class Retest(TestCase):
    def test_known_charge(self):
        row = lab.trial(0,"reference")
        self.assertEqual(len(row["baskets"]),2)
        for t in row["baskets"]:
            self.assertEqual(D(t["spread"]),2)
            self.assertEqual(D(t["net"]),D(t["mid"])-D(t["spread"])-D(t["slippage"])-D(t["fees"]))

    def test_mismatch(self):
        trade = dict(entries=[],exits=[],fees="0",net="1")
        self.assertRaises(MarketDataDenied, lab.attribute, trade, {})

    def test_stress(self):
        a,b = [lab.totals([lab.trial(0,"reference",bps)]) for bps in (25,75)]
        self.assertEqual(a["mid"],b["mid"])
        self.assertGreater(D(b["slippage"]),D(a["slippage"]))

    def test_sparse(self):
        fit = {k:dict(net="30",closed=1) for k in lab.RULES}
        self.assertRaises(MarketDataDenied,lab.select,fit)
        fit["early"] = dict(net="-1",closed=10)
        self.assertEqual(lab.select(fit),"early")

    def test_early_exit(self):
        self.assertEqual(len(lab.trial(0,"early")["baskets"]),1)

    def test_different_seed(self):
        self.assertNotEqual(fixture(0)[1],fixture(0,retest=True)[1])

    def test_bounds(self):
        for args in ((96,"early"), (0,"unknown"), (0,"early",0)):
            self.assertRaises(MarketDataDenied,lab.trial,*args)

    def test_shadow(self):
        votes = {"spot/UP/correct":9,"spot/UP/wrong_way":1,"spot/WARMUP/correct":100,
                 "spot/DOWN/correct":5,"spot/RANGE/wrong_way":12}
        mask = lab.learn_mask(votes)
        self.assertEqual(mask,["spot/UP"])
        scores = lab.score_mask(votes,mask)["spot"]
        self.assertEqual(scores,dict(correct=14,wrong_way=13,kept_correct=9,kept_wrong_way=1))

    def test_stress_blocks(self):
        scores = {k:dict(closed=6,net="1") for k in ("fit","validation","test","stress")}
        scores["stress"]["net"] = "0"
        self.assertEqual(lab.diagnose(scores),["stress_nonpositive"])
