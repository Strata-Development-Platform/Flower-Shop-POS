import sqlite3
import unittest
from unittest.mock import Mock

from app import cardpointe_execution as execution, gateway_reversals as returns
from app.cardpointe import GatewayUncertain


class CardReturnInquiry(unittest.TestCase):
    def setUp(self):
        self.ref = "123456789012"
        self.sale = dict(id="sale", provider="cardpointe", environment="uat", merchant="shop",
                         amount_cents=5792, retrieval_ref=self.ref, status="posted")
        self.reply = dict(merchid="shop", orderid="sale", retref=self.ref, respstat="A",
                          respcode="000", setlstat="Voided", amount="0.00")
        self.gateway = Mock(merchant_id="shop")
        self.gateway.inquire.return_value = self.reply
        self.void = dict(id="return", kind="void", status="posted", amount_cents=5792,
                         retrieval_ref=self.ref)

    def inspect(self, *items):
        result = returns.inspect_payment(self.gateway, self.sale, items, environment="uat")
        self.gateway.authorize.assert_not_called()
        self.gateway.refund.assert_not_called()
        self.gateway.void.assert_not_called()
        return result["observed_status"]

    def test_matching_void_is_read_only_and_never_approves_a_sale(self):
        for amount in ("0.00", 0, "57.92", None):
            self.reply["amount"] = amount
            self.assertEqual(self.inspect(self.void), "voided")
            self.assertEqual(execution.classify_inquiry(self.reply, self.sale)[0], "review")
        self.assertEqual(self.sale["status"], "posted")

    def test_ticket_and_rejected_order_history(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        for table in ("gateway_reversals", "gateway_refund_intents", "gateway_collection_refund_intents"):
            db.execute(f"CREATE TABLE {table}(attempt_id,id,kind,status,amount_cents,retrieval_ref)")
        for table, status, sale_status in (("gateway_refund_intents","posted","posted"),
                                            ("gateway_reversals","verified","approved")):
            self.sale["status"] = sale_status
            db.execute(f"INSERT INTO {table} VALUES('sale','return','void',?,5792,?)", (status,self.ref))
            records = returns.history(db, ["sale"])["sale"]
            self.assertEqual(self.inspect(*records), "voided")
            db.execute(f"DELETE FROM {table}")

    def test_conflicts_stay_under_review(self):
        self.assertEqual(self.inspect(), "review")
        for change in (dict(status="sending"),dict(amount_cents=500),dict(retrieval_ref="999999999999")):
            self.assertEqual(self.inspect({**self.void, **change}), "review")
        for change in (dict(merchid="other"),dict(orderid="other"),dict(retref="999999999999"),
                       dict(timeoutresp="Y"),dict(respcode="62"),dict(respstat="C"),
                       dict(amount="12.34"),dict(amount="bad"),dict(setlstat="Accepted")):
            self.gateway.inquire.return_value = {**self.reply, **change}
            self.assertEqual(self.inspect(self.void), "review", change)

    def test_ordinary_sale_still_requires_original_amount(self):
        self.reply.update(setlstat="Accepted")
        self.assertEqual(self.inspect(), "review")
        self.reply.update(amount="57.92")
        self.assertEqual(self.inspect(), "approved")
        self.assertEqual(self.inspect(self.void), "review")

    def test_full_and_partial_refunds_require_separate_matching_evidence(self):
        self.reply.update(setlstat="Accepted", amount="57.92")
        credit = dict(self.void, kind="refund", retrieval_ref="123456789013")
        evidence = dict(self.reply, orderid="return", retref=credit["retrieval_ref"], amount="-57.92")
        self.gateway.inquire.side_effect = [self.reply, evidence]
        self.assertEqual(self.inspect(credit), "refunded")
        credit["amount_cents"] = 1000
        self.gateway.inquire.side_effect = [self.reply, evidence]
        self.assertEqual(self.inspect(credit), "review")
        self.gateway.inquire.side_effect = [self.reply, dict(evidence,amount="-10.00")]
        self.assertEqual(self.inspect(credit), "partially_refunded")
        self.gateway.inquire.side_effect = [self.reply, GatewayUncertain("offline")]
        self.assertEqual(self.inspect(credit), "review")


class SandboxEndpoints(unittest.TestCase):
    def test_existing_ticket_and_rejection_void_inquiries_are_read_only(self):
        import asyncio
        import json
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from app import main as pos

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)

        def connect():
            db = sqlite3.connect(temp.name + "/sandbox.sqlite")
            db.row_factory = sqlite3.Row
            return db

        db = connect()
        self.addCleanup(db.close)
        pos.gateway_attempts.initialize(db)
        for module in (pos.gateway_reversals, pos.gateway_refunds, pos.gateway_collection_refunds):
            db.execute(module.SCHEMA)
        db.execute("CREATE TABLE checkout_requests(request_key,response)")
        replies = {}
        for i, cents in enumerate((5792, 5792, 1053)):
            key, ref = str(i), str(123456789012 + i)
            rejected = i == 1
            db.execute("""INSERT INTO gateway_payment_attempts
                (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,
                 status,retrieval_ref,ledger_key,created_at,updated_at)
                VALUES(?,?,'cardpointe','123','uat',?,'1','hash',?,?,?,'now','now')""",
                (key,key,cents,"approved" if rejected else "posted",ref,None if rejected else key))
            if rejected:
                db.execute("INSERT INTO gateway_reversals VALUES('r',?,'1','void',?,'verified',?,'now','now')",
                           (key,cents,ref))
            else:
                db.execute("""INSERT INTO gateway_refund_intents VALUES
                    (?,?,?,1,1,1,1,1,?,'test','void','posted',?,?,'now','now')""",
                    (key,key,key,cents,ref,i+1))
            replies[ref] = dict(merchid="123", orderid=key, retref=ref, respstat="A",
                                respcode="000", amount="0.00", setlstat="Voided")
        db.commit()
        before = db.execute("PRAGMA data_version").fetchone()[0]
        credentials = pos.cardpointe_settings.validate_environment(
            {"site":"test-uat", "merchant_id":"123", "username":"test-user", "password":"test-password"}, "uat")
        gateway = Mock(merchant_id="123")
        gateway.inquire.side_effect = replies.__getitem__
        token = pos.staff.CURRENT.set(SimpleNamespace(id=1,admin=True,register=1))
        self.addCleanup(pos.staff.CURRENT.reset, token)
        with patch.multiple(pos, get_db=connect, guard=AsyncMock(return_value=None),
                            CARDPOINTE_CONFIG=Path(temp.name)/"cardpointe",
                            gateway_preview_allowed=lambda request: None,
                            cardpointe_sandbox_ledger_enabled=lambda: True), \
             patch.object(pos.cardpointe_settings, "read", return_value=credentials), \
             patch.object(pos.cardpointe, "CardPointe", return_value=gateway):
            rows = json.loads(asyncio.run(pos.cardpointe_sandbox_context(None)).body)["attempts"]
            self.assertEqual(len(rows), 3)
            for row in rows:
                self.assertEqual(row["recorded_return"], "voided")
                result = json.loads(pos.sandbox_inspect(row["id"], "1").body)
                self.assertEqual(result["observed_status"], "voided")
                self.assertFalse(result["changed"])
            self.assertEqual(pos.sandbox_inspect("1", "other").status_code, 404)
        self.assertEqual(db.execute("PRAGMA data_version").fetchone()[0], before)
        self.assertEqual(gateway.inquire.call_count, 3)
        gateway.authorize.assert_not_called()
        gateway.refund.assert_not_called()
        gateway.void.assert_not_called()
