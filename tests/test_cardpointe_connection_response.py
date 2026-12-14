import json
import socket
import ssl
import unittest
from unittest.mock import MagicMock, Mock
from urllib.error import HTTPError, URLError
from urllib.request import Request
from app.cardpointe import CardPointe, GatewayUncertain, NoRedirect

class ConnectionResponseTests(unittest.TestCase):
    def setUp(self):
        self.gateway = CardPointe("fts", "123456", "test-api-user", "test-api-password", timeout=15)

    def test_expected_responses_and_unexpected_response(self):
        for body, expected in [
            (b"CardConnect REST Servlet", True),
            (b"CardConnect REST Servlet.", True),
            (b'<html lang="en"><body><h1>CardConnect REST Servlet</h1></body></html>', True),
            (b' \n<html lang="en">\n<body>\n<h1> CardConnect REST Servlet. </h1>\n</body>\n</html>\n', True),
            (b"unexpected", False),
            (b"", False),
            (b'{"message":"CardConnect REST Servlet"}', False),
            (b'<html lang="en"><body><h1>CardConnect REST Servlet</h1><p>Access denied</p></body></html>', False),
            (b" " * 4096 + b"CardConnect REST Servlet", False),
        ]:
            with self.subTest(body=body):
                response = MagicMock()
                response.__enter__.return_value.read.return_value = body
                self.gateway._opener.open = MagicMock(return_value=response)
                if expected:
                    self.assertTrue(self.gateway.test_connection())
                else:
                    with self.assertRaises(GatewayUncertain) as failure:
                        self.gateway.test_connection()
                    self.assertIn("unexpected or oversized",failure.exception.diagnostic)
                response.__enter__.return_value.read.assert_called_once_with(4097)

    def test_only_credentials_are_sent_to_the_https_base_url(self):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b"CardConnect REST Servlet"
        self.gateway._opener.open = Mock(return_value=response)
        self.gateway._request = Mock(side_effect=AssertionError("Payment endpoints must not be used"))
        self.assertTrue(self.gateway.test_connection())
        self.gateway._opener.open.assert_called_once()
        request = self.gateway._opener.open.call_args.args[0]
        self.assertEqual(request.full_url,"https://fts.cardconnect.com/cardconnect/rest/")
        self.assertEqual(request.get_method(),"PUT")
        self.assertEqual(json.loads(request.data),{"merchid":"123456"})
        self.assertTrue(request.get_header("Authorization").startswith("Basic "))
        self.assertEqual(request.get_header("Content-type"),"application/json")
        self.assertEqual(self.gateway._opener.open.call_args.kwargs,{"timeout":15})
        self.gateway._request.assert_not_called()

    def test_connection_failures_have_safe_actionable_diagnostics(self):
        private = "private-sentinel"
        for error, expected in (
            (HTTPError("",401,private,{},None),"API credentials (HTTP 401)"),
            (HTTPError("",403,private,{},None),"HTTP 403"),
            (HTTPError("",503,private,{},None),"HTTP 503"),
            (HTTPError("",302,private,{"Location":"https://other.example/"},None),"redirect"),
            (TimeoutError(private),"timed out"),
            (URLError(TimeoutError(private)),"timed out"),
            (socket.gaierror(-2,private),"resolve"),
            (URLError(socket.gaierror(-2,private)),"resolve"),
            (ssl.SSLCertVerificationError(1,private),"certificate"),
            (URLError(ssl.SSLCertVerificationError(1,private)),"certificate"),
            (ssl.SSLError(1,private),"secure connection"),
            (URLError(ssl.SSLError(1,private)),"secure connection"),
            (ConnectionError(private),"network connection"),
            (URLError(private),"network connection"),
            (ValueError(private),"unexpected or oversized"),
        ):
            with self.subTest(error=type(error).__name__,expected=expected):
                self.gateway._opener.open = Mock(side_effect=error)
                with self.assertRaises(GatewayUncertain) as failure:
                    self.gateway.test_connection()
                self.assertIn(expected,failure.exception.diagnostic)
                self.assertNotIn(private,str(failure.exception))
                self.assertNotIn(private,failure.exception.diagnostic)
                self.assertIsNone(failure.exception.__cause__)
                self.gateway._opener.open.assert_called_once()

    def test_credentials_cannot_follow_a_redirect(self):
        handler = next(handler for handler in self.gateway._opener.handlers if isinstance(handler,NoRedirect))
        request = Request(self.gateway.base,headers={"Authorization":"Basic private-sentinel"})
        for target in ("http://fts.cardconnect.com/cardconnect/rest/", "https://other.example/"):
            with self.subTest(target=target):
                self.assertIsNone(handler.redirect_request(request,None,302,"Found",{},target))
