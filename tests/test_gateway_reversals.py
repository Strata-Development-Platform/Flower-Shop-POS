import sqlite3
import unittest
from unittest.mock import Mock
from app import gateway_attempts as attempts, gateway_reversals as reversals
from app.cardpointe import GatewayUncertain

class ReversalTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.db.execute(reversals.SCHEMA)
        self.db.commit()
        self.key=attempts.prepare(self.db,checkout_key="test",provider="cardpointe",merchant="123",
            environment="uat",amount_cents=1000,actor="1",context_hash="a"*64)["id"]
        attempts.claim(self.db,self.key)
        attempts.record(self.db,self.key,status="approved",retrieval_ref="123456789012")
        self.gateway=Mock(merchant_id="123")
        self.original={"merchid":"123","retref":"123456789012","orderid":self.key,
            "respstat":"A","amount":"10.00","setlstat":"Queued for Capture","voidable":"Y"}

    def test_verified_void(self):
        self.gateway.inquire.side_effect=[self.original,{**self.original,"setlstat":"Voided"}]
        result=reversals.reverse(self.db,self.gateway,self.key,"1")
        self.assertEqual((result["kind"],result["status"]),("void","verified"))
        self.assertEqual(reversals.reverse(self.db,self.gateway,self.key,"1"),result)
        self.gateway.void.assert_called_once_with("123456789012")
        self.gateway.refund.assert_not_called()

    def test_uncertain_void_not_repeated(self):
        self.gateway.inquire.return_value=self.original
        self.gateway.void.side_effect=GatewayUncertain("network")
        result=reversals.reverse(self.db,self.gateway,self.key,"1")
        self.assertEqual(result["status"],"uncertain")
        self.assertEqual(reversals.reverse(self.db,self.gateway,self.key,"1"),result)
        self.gateway.void.assert_called_once()
        self.gateway.inquire.return_value={**self.original,"setlstat":"Voided"}
        self.assertEqual(reversals.reconcile(self.db,self.gateway,self.key,"1")["status"],"verified")

    def test_settled_refund_requires_distinct_verified_reference(self):
        def inquiry(ref):
            if ref=="123456789012":
                return {**self.original,"setlstat":"Accepted","refundable":"Y"}
            row=reversals.get(self.db,self.key)
            return {**self.original,"retref":"123456789013","orderid":row["id"],"amount":"-10.00"}
        self.gateway.inquire.side_effect=inquiry
        self.gateway.refund.return_value={"merchid":"123","retref":"123456789013"}
        result=reversals.reverse(self.db,self.gateway,self.key,"1")
        self.assertEqual((result["kind"],result["status"]),("refund","verified"))
        self.gateway.refund.assert_called_once_with("123456789012",1000,order_id=result["id"])
        self.gateway.void.assert_not_called()

    def test_mismatched_original_blocks_reversal(self):
        self.gateway.inquire.return_value={**self.original,"amount":"9.00"}
        with self.assertRaises(ValueError):
            reversals.reverse(self.db,self.gateway,self.key,"1")
        self.assertIsNone(reversals.get(self.db,self.key))
        self.gateway.void.assert_not_called()

    def test_wrong_actor_blocked(self):
        with self.assertRaises(ValueError):
            reversals.reverse(self.db,self.gateway,self.key,"2")
        self.gateway.inquire.assert_not_called()

    def test_authorized_administrator_can_reverse_another_operators_sandbox_attempt(self):
        self.gateway.inquire.side_effect=[self.original,{**self.original,"setlstat":"Voided"}]
        result=reversals.reverse(self.db,self.gateway,self.key,'admin',administrator=True)
        self.assertEqual((result['status'],result['actor']),('verified','admin'))
