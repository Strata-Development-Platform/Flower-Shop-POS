import sqlite3
import unittest
from unittest.mock import Mock
from app import gateway_attempts as attempts, cardpointe_execution as execution
from app.cardpointe import GatewayUncertain

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.key=attempts.prepare(self.db,checkout_key="recovery",provider="cardpointe",merchant="123",
            environment="uat",amount_cents=1000,actor="1",context_hash="a"*64)["id"]
        attempts.claim(self.db,self.key)
        self.gateway=Mock(merchant_id="123")
        self.evidence={"merchid":"123","orderid":self.key,"retref":"123456789012",
            "respstat":"A","respcode":"000","setlstat":"Queued for Capture","amount":"10.00"}

    def test_verified_approval(self):
        attempts.record(self.db,self.key,status="uncertain")
        self.gateway.inquire_order.return_value=[self.evidence]
        row=execution.reconcile(self.db,self.gateway,self.key,environment="uat")
        self.assertEqual(row["status"],"approved")
        self.assertEqual(row["retrieval_ref"],"123456789012")
        self.gateway.authorize.assert_not_called()
        self.assertFalse(attempts.claim(self.db,self.key))

    def test_mismatched_evidence_remains_uncertain(self):
        attempts.record(self.db,self.key,status="uncertain")
        self.gateway.inquire_order.return_value=[{**self.evidence,"amount":"9.00"}]
        self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"uncertain")

    def test_ambiguous_and_missing_evidence(self):
        attempts.record(self.db,self.key,status="review")
        for value in ([],[self.evidence,self.evidence]):
            self.gateway.inquire_order.return_value=value
            self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"review")
        self.gateway.inquire_order.side_effect=GatewayUncertain("network")
        self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"review")

    def test_active_sender_cannot_be_reconciled(self):
        with self.assertRaises(ValueError):
            execution.reconcile(self.db,self.gateway,self.key,environment="uat")
        self.gateway.inquire_order.assert_not_called()

    def test_accepted_for_funding_recovery(self):
        attempts.record(self.db,self.key,status="uncertain")
        self.gateway.inquire_order.return_value=[{**self.evidence,"setlstat":"Accepted"}]
        self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"approved")
