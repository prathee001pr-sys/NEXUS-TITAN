from unittest import TestCase
from unittest.mock import Mock,patch
from nexus_titan.data import dhan_readonly as feed


class Timer(TestCase):
    def setUp(self):
        self.module=Mock()
        self.module.isEnabledForTrace.return_value=False
        self.module.WebSocketTimeoutException=type('SocketTimeout',(Exception,),{})
        self.module.WebSocketBadStatusException=type('BadStatus',(Exception,),{})
        self.module.WebSocketConnectionClosedException=type('Closed',(Exception,),{})
        self.raw=self.module.create_connection.return_value
        self.raw.getstatus.return_value=101

    def connection(self):
        with patch.dict('sys.modules',websocket=self.module):
            return feed._socket('12345','fixture')

    def test_upgrade_and_receive_separate(self):
        ws=self.connection()
        self.assertEqual(self.module.create_connection.call_args.kwargs['timeout'],15)
        self.raw.settimeout.assert_called_once_with(5)
        self.assertEqual(self.module.create_connection.call_args.kwargs['redirect_limit'],0)
        ws.close()
        self.raw.close.assert_called_once_with(timeout=2)
        self.raw.shutdown.assert_called_once()

    def test_receive_timeout_remains_fatal_to_receive(self):
        ws=self.connection()
        self.raw.recv.side_effect=self.module.WebSocketTimeoutException()
        with self.assertRaises(ConnectionResetError):ws.recv()

    def test_handshake_timeout_classified(self):
        self.module.create_connection.side_effect=self.module.WebSocketTimeoutException()
        with self.assertRaises(TimeoutError):self.connection()
        self.raw.settimeout.assert_not_called()

    def test_invalid_status_shutdown(self):
        self.raw.getstatus.return_value=200
        with self.assertRaises(feed.MarketDataDenied):self.connection()
        self.raw.shutdown.assert_called_once()
        self.raw.settimeout.assert_not_called()

    def test_set_timeout_failure_shutdown(self):
        self.raw.settimeout.side_effect=ValueError('fixture')
        with self.assertRaises(feed.MarketDataDenied):self.connection()
        self.raw.shutdown.assert_called_once()

    def test_close_failure_shutdown(self):
        ws=self.connection()
        self.raw.close.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):ws.close()
        self.raw.shutdown.assert_called_once()
