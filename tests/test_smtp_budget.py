"""Rolling SMTP limits, shared cooldowns and safe batch continuation."""
from contextlib import closing, nullcontext
from email import policy
from email.message import EmailMessage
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
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    get_db = get_rw

    def deliver(self, *accounts, relay=None):
        messages = [({"account_key": f"customer:{index}"}, index) for index in accounts]
        return statement_email.deliver(self, relay or self.relay, "test-password", messages)

    def queue(self, *accounts):
        self.enterContext(patch.object(statement_email, "configuration", return_value=(self.relay, "test-password")))
        request = "queued-batch"
        messages = []
        for account in accounts:
            message = EmailMessage(policy=policy.SMTP)
            message["To"] = f"customer{account}@example.test"
            message.set_content(f"Approved statement {account}")
            message._pos_pdf_source = f"<p>Approved statement {account}</p>"
            message._pos_pdf_filename = f"statement-{account}.pdf"
            message._pos_additional_pdfs = []
            messages.append(({"account_key": f"customer:{account}"}, message))
        with closing(self.get_rw()) as db, db:
            db.execute("INSERT INTO statement_email_requests VALUES (?,1,'preview','{}')", (request,))
            statement_email.enqueue(db, request, self.relay, messages)
        return request

    def outcome(self, request):
        with closing(self.get_db()) as db:
            return statement_email.batch_result(db, request, "{}")

    def read_settings(self, db):
        return {}

    def audit(self, *_args, **_kwargs):
        pass

    def test_background_worker_drains_batch_from_disk_as_quota_reopens(self):
        request = self.queue(1, 2, 3, 4, 5)
        statement_email.dispatch(self, request)
        self.assertEqual(self.outcome(request)["sent"], ["customer:1", "customer:2", "customer:3"])
        self.assertEqual(self.outcome(request)["queued"], ["customer:4", "customer:5"])
        self.now += 59
        statement_email.dispatch(self)
        self.assertEqual(self.connection.send_message.call_count, 3)
        self.now += 2
        statement_email.dispatch(self)
        self.assertEqual(self.outcome(request)["queued"], [])
        self.assertEqual(self.outcome(request)["sent"], [f"customer:{i}" for i in range(1, 6)])
        last = self.connection.send_message.call_args.args[0]
        self.assertEqual(last["To"], "customer5@example.test")
        self.assertEqual(last._pos_pdf_filename, "statement-5.pdf")
        with closing(self.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM smtp_email_queue WHERE message IS NOT NULL").fetchone()[0], 0)

    def test_provider_cooldown_resumes_definite_deferral_without_resending_accepted_mail(self):
        request = self.queue(1, 2, 3)
        self.connection.send_message.side_effect = [None, smtplib.SMTPDataError(421, b"4.7.0 throttled"), None, None]
        statement_email.dispatch(self)
        self.assertEqual(self.outcome(request)["queued"], ["customer:2", "customer:3"])
        self.now += 899
        statement_email.dispatch(self)
        self.assertEqual(self.connection.send_message.call_count, 2)
        self.now += 2
        statement_email.dispatch(self)
        calls = self.connection.send_message.call_args_list
        self.assertEqual([call.args[0]["To"] for call in calls], [f"customer{i}@example.test" for i in (1, 2, 2, 3)])
        self.assertEqual(self.outcome(request)["queued"], [])

    def test_temporary_rejection_retries_only_the_refused_recipient(self):
        request = self.queue(1, 2, 3)
        self.connection.send_message.side_effect = [
            smtplib.SMTPDataError(451, b"4.3.0 Temporary server error"),
            None,
            smtplib.SMTPRecipientsRefused({"customer3@example.test": (550, b"5.1.1 No such user")}),
            None,
        ]
        statement_email.dispatch(self)
        result = self.outcome(request)
        self.assertEqual(result["queued"], ["customer:1"])
        self.assertEqual(result["sent"], ["customer:2"])
        self.assertEqual(result["failed"], ["customer:3"])
        self.assertIn("retry it automatically", result["issue"])
        self.now += 59
        statement_email.dispatch(self)
        self.assertEqual(self.connection.send_message.call_count, 3)
        self.now += 1
        statement_email.dispatch(self)
        self.assertEqual(self.outcome(request)["sent"], ["customer:1", "customer:2"])
        self.assertEqual([call.args[0]["To"] for call in self.connection.send_message.call_args_list],
                         [f"customer{i}@example.test" for i in (1, 2, 3, 1)])

    def test_temporary_recipient_rejections_stop_after_three_backoffs(self):
        request = self.queue(1)
        self.connection.send_message.side_effect = smtplib.SMTPRecipientsRefused({
            "customer1@example.test": (450, b"4.2.0 Mailbox temporarily unavailable")})
        statement_email.dispatch(self)
        for attempt, delay in enumerate((60, 120, 240), 1):
            self.now += delay - 1
            statement_email.dispatch(self)
            self.assertEqual(self.connection.send_message.call_count, attempt)
            self.assertEqual(self.outcome(request)["queued"], ["customer:1"])
            self.now += 1
            statement_email.dispatch(self)
        self.assertEqual(self.outcome(request)["failed"], ["customer:1"])
        self.assertIn("after several retries", self.outcome(request)["issue"])
        self.now += 86400
        statement_email.dispatch(self)
        self.assertEqual(self.connection.send_message.call_count, 4)

    def test_expired_sending_lease_is_unconfirmed_and_only_waiting_messages_resume(self):
        request = self.queue(1, 2)
        key, _, lease = statement_email.claim_batch(self, request)
        self.assertTrue(statement_email.set_message_state(self, key, lease, "customer:1", "sending"))
        self.assertIsNone(statement_email.claim_batch(self, request))
        self.now += statement_email.QUEUE_LEASE + 1
        statement_email.dispatch(self)
        self.assertEqual(self.outcome(request)["uncertain"], ["customer:1"])
        self.assertEqual(self.outcome(request)["sent"], ["customer:2"])
        self.connection.send_message.assert_called_once()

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
