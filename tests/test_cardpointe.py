import unittest
from unittest.mock import Mock
from app.cardpointe import CardPointe

class CardPointeTests(unittest.TestCase):
    def setUp(self):
        self.gateway = CardPointe("example", "123456", "user", "password")
        self.gateway._request = Mock(return_value={"respstat": "A", "retref": "123"})

    def test_authorize(self):
        self.gateway.authorize(token="9000000000000000", cents=1234, order_id="attempt-1")
        self.gateway._request.assert_called_once_with("auth", {
            "account": "9000000000000000", "amount": "12.34",
            "orderid": "attempt-1", "capture": "Y"})

    def test_optional_sandbox_receipt_request_uses_documented_flag(self):
        self.gateway.authorize(token="9000000000000000",cents=1234,order_id="attempt-1",receipt=True)
        self.assertEqual(self.gateway._request.call_args.args[1]["receipt"],"y")

    def test_reject_pan(self):
        with self.assertRaises(ValueError):
            self.gateway.authorize(token="4111111111111111", cents=100, order_id="attempt-1")
        self.gateway._request.assert_not_called()

    def test_invalid_amount(self):
        for amount in (0, -1, 1.5, True):
            with self.assertRaises(ValueError):
                self.gateway.amount(amount)

    def test_refund(self):
        self.gateway.refund("123", 500)
        self.gateway._request.assert_called_once_with("refund", {"retref": "123", "amount": "5.00"})

    def test_invalid_reference(self):
        with self.assertRaises(ValueError):
            self.gateway.inquire("../other")

    def test_invalid_site(self):
        with self.assertRaises(ValueError):
            CardPointe("evil.example", "123", "user", "password")
