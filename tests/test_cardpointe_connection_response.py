import unittest
from unittest.mock import MagicMock
from app.cardpointe import CardPointe, GatewayUncertain

class ConnectionResponseTests(unittest.TestCase):
    def test_expected_responses_and_unexpected_response(self):
        gateway = CardPointe("fts-uat", "800000070404", "user", "password")
        for body, expected in [
            (b"CardConnect REST Servlet", True),
            (b'<html lang="en"><body><h1>CardConnect REST Servlet</h1></body></html>', True),
            (b"unexpected", False),
        ]:
            with self.subTest(body=body):
                response = MagicMock()
                response.__enter__.return_value.read.return_value = body
                gateway._opener.open = MagicMock(return_value=response)
                if expected:
                    self.assertTrue(gateway.test_connection())
                else:
                    with self.assertRaises(GatewayUncertain):
                        gateway.test_connection()
