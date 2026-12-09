import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from app import cardpointe_execution as execution
from app.cardpointe import CardPointe


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.row = dict(id="attempt", merchant="123", provider="cardpointe",
                        environment="uat", status="review", retrieval_ref=None, amount_cents=527)
        self.reply = dict(retref="123456789012", merchid="123", orderid="attempt",
                          respstat="A", respcode="00", amount="5.27", setlstat="Accepted")
        self.gateway = Mock(merchant_id="123")

    def inspect(self, response):
        self.gateway.inquire_order.return_value = response
        return execution.inspect_attempt(self.gateway, self.row, environment="uat")

    def test_identity_amount_and_status_still_required(self):
        for key in ("retref", "merchid", "orderid", "amount", "respstat", "setlstat"):
            result = self.inspect(dict(self.reply, **{key: "private-value"}, resptext="private-value"))
            self.assertEqual(result["observed_status"], "review")
            self.assertIn("respcode=00", result["diagnostic"])
            self.assertNotIn("private-value", str(result))
        self.gateway.authorize.assert_not_called()

    def test_confirmed_results(self):
        self.assertEqual(self.inspect([self.reply])["observed_status"], "approved")
        self.assertEqual(self.inspect(dict(self.reply, respstat="C", setlstat="Declined"))["observed_status"], "declined")

    def test_ambiguous_results(self):
        for rows in ([], [self.reply, self.reply]):
            self.assertIn("Expected one", self.inspect(rows)["diagnostic"])
        self.assertIn("timeout", self.inspect(dict(self.reply, respcode="62"))["diagnostic"])

    def test_transport(self):
        self.gateway = CardPointe("fts-uat", "123", "test", "test")
        for error, expected in [(TimeoutError("private"), "timed out"),
                                (HTTPError("", 503, "private", {}, None), "HTTP 503")]:
            self.gateway._opener = Mock()
            self.gateway._opener.open.side_effect = error
            self.row["retrieval_ref"] = self.reply["retref"]
            result = execution.inspect_attempt(self.gateway, self.row, environment="uat")
            self.assertEqual(result["observed_status"], "uncertain")
            self.assertIn(expected, result["diagnostic"])
            self.assertNotIn("private", str(result))

    def test_authorization_log_excludes_raw_fields(self):
        self.gateway.authorize.return_value = dict(respcode="12", resptext="private", account="private")
        with patch.object(execution, "attempts") as attempts, self.assertLogs(execution.__name__) as logs:
            attempts.get.return_value = self.row
            execution.execute(None, self.gateway, "attempt", token="9"*16, environment="uat")
            attempts.record.assert_called_once_with(None, "attempt", status="review")
        self.assertIn("respcode=12", str(logs.output))
        self.assertNotIn("private", str(logs.output))
        self.assertNotIn("9"*16, str(logs.output))
