"""Rolling SMTP limits, shared cooldowns and safe batch continuation."""
from contextlib import closing, nullcontext
from pathlib import Path
import smtplib
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app import smtp_relay, statement_email


class SmtpBudgetTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "budget.sqlite"
        with closing(self.get_rw()) as db, db:
            statement_email.migrate(db)
        self.now = 1000.0
        self.enterContext(patch.object(statement_email, "time", SimpleNamespace(time=lambda: self.now)))
        self.enterContext(patch.object(statement_email.print_documents, "attach_pdf"))
        self.connection = Mock()
        self.connected = self.enterContext(patch.object(smtp_relay, "connected", return_value=nullcontext(self.connection)))
        self.relay = smtp_relay.validated_settings({
            "smtp_host": "smtp.aol.com",
            "smtp_username": "Shop@aol.com",
            "smtp_from_address": "shop@aol.com",
        })

    def get_rw(self):
        return sqlite3.connect(self.path)

    get_db = get_rw

    def deliver(self, *accounts, relay=None):
        messages = [({"account_key": f"customer:{index}"}, index) for index in accounts]
        return statement_email.deliver(self, relay or self.relay, "test-password", messages)

    def test_aol_yahoo_and_custom_use_three_per_rolling_minute(self):
        for host in ("smtp.aol.com", "smtp.mail.yahoo.com", "mail.example.test"):
            self.assertEqual(smtp_relay.send_limits({**self.relay, "smtp_host": host}), (3, 0))
        result = self.deliver(1, 2, 3, 4, 5)
        self.assertEqual(result["sent"], ["customer:1", "customer:2", "customer:3"])
        self.assertEqual(result["not_attempted"], ["customer:4", "customer:5"])
        self.assertTrue(result["limited"])
        self.now += 59.9
        self.deliver(4, relay={**self.relay, "smtp_username": "shop@AOL.COM"})
        self.connected.assert_called_once()
        self.now += .2
        self.assertEqual(self.deliver(4, 5)["sent"], ["customer:4", "customer:5"])
        self.assertEqual([call.args[0] for call in self.connection.send_message.call_args_list], [1, 2, 3, 4, 5])

    def test_daily_cap_and_provider_hold_survive_separate_requests(self):
        relay = {**self.relay, "smtp_limit_per_day": "2"}
        self.deliver(1, 2, relay=relay)
        self.now += 120
        self.assertEqual(self.deliver(3, relay=relay)["not_attempted"], ["customer:3"])
        self.connection.send_message.side_effect = smtplib.SMTPDataError(550, b"5.4.5 Daily sending quota exceeded")
        second = {**self.relay, "smtp_username": "other@aol.com"}
        refusal = self.deliver(3, 4, relay=second)
        self.assertEqual(refusal["deferred"], ["customer:3"])
        self.assertEqual(refusal["not_attempted"], ["customer:4"])
        self.now += 60
        self.assertEqual(self.deliver(3, relay=second)["not_attempted"], ["customer:3"])
        self.assertEqual(self.connection.send_message.call_count, 3)
        self.now += 86400
        self.connection.send_message.side_effect = None
        self.assertEqual(self.deliver(3, relay=second)["sent"], ["customer:3"])

    def test_definite_throttle_defers_but_disconnect_remains_uncertain(self):
        self.connection.send_message.side_effect = [
            None, smtplib.SMTPRecipientsRefused({"mail@example.test": (421, b"4.7.0 throttled")})
        ]
        outcome = self.deliver(1, 2, 3)
        self.assertEqual((outcome["sent"], outcome["deferred"], outcome["not_attempted"]),
                         (["customer:1"], ["customer:2"], ["customer:3"]))
        self.assertEqual(outcome["uncertain"], [])
        self.now += 901
        self.connection.send_message.side_effect = smtplib.SMTPServerDisconnected("closed during send")
        outcome = self.deliver(2, 3)
        self.assertEqual(outcome["uncertain"], ["customer:2"])
        self.assertEqual(outcome["not_attempted"], ["customer:3"])
        self.assertNotIn("deferred", outcome)
