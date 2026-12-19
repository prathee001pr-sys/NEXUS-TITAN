from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock
from nexus_titan.data.kite_session import DataSession
from nexus_titan.data.kite_readonly import IST, MarketDataDenied


class SessionTests(TestCase):
    def setUp(self):
        self.now = datetime(2026,12,18,10,tzinfo=IST)
        self.session = DataSession("fixture",clock=lambda:self.now)
        self.login = Mock(key="fixture")
        self.login.finish.return_value = "dummy"
        self.sdk = Mock()

    def start(self, flag=True):
        self.session.activate(self.login,"owner",[],sdk=self.sdk,secret="fake",
                              expected_user="test",authorized=flag)

    def test_disabled(self):
        self.assertRaises(MarketDataDenied,self.start,False)
        self.login.finish.assert_not_called()
        self.assertRaises(MarketDataDenied,self.session.instruments)

    def test_expiry(self):
        self.start()
        self.sdk.set_access_token.assert_called_once_with(None)
        client = self.session._client
        client.instruments = Mock()
        self.now += timedelta(hours=20)
        self.assertRaises(MarketDataDenied,self.session.instruments)
        client.instruments.assert_not_called()
        self.assertFalse(client.authorized)
        self.assertEqual(client.access_token,"")

    def test_expiry_in_flight(self):
        self.start()
        def late(**kwargs):
            self.now += timedelta(days=1)
            return "expired"
        self.session._client.instruments = late
        self.assertRaises(MarketDataDenied,self.session.instruments)

    def test_refused_request_pauses(self):
        self.start()
        self.session._client.instruments = Mock(side_effect=OSError("fixture"))
        self.assertRaises(MarketDataDenied,self.session.instruments)
        self.assertIsNone(self.session._client)

    def test_synthetic_cannot_attach(self):
        self.start()
        factory = Mock()
        self.assertRaises(MarketDataDenied,self.session.attach,Mock(synthetic=True),[],factory)
        factory.assert_not_called()

    def test_close_revokes(self):
        self.start()
        self.session.close()
        self.assertRaises(MarketDataDenied,self.session.read)
