import sqlite3
import unittest
from unittest.mock import Mock
from app import gateway_attempts as attempts, gateway_reversals as reversals, gateway_settlement as settlement

class SettlementTests(unittest.TestCase):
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
        self.txn={"retref":"123456789012","setlamount":"10.00","setlstat":"Y","salesdoc":self.key}
        self.batch={"merchid":"123","batchid":"1234","txns":[self.txn]}
        self.gateway.settlement_batch.return_value=[self.batch]

    def report(self,environment="uat"):
        return settlement.report(self.db,self.gateway,environment,"1234")

    def test_match_without_ledger_write(self):
        before=self.db.total_changes
        result=self.report()
        self.assertEqual(result["matched_count"],1)
        self.assertEqual(result["net_cents"],1000)
        self.assertFalse(result["bank_funding_verified"])
        self.assertFalse(result["ledger_changed"])
        self.assertEqual(self.db.total_changes,before)

    def test_discrepancies(self):
        for key,value,expected in (("salesdoc","other","identity_mismatch"),
                ("setlamount","11.00","amount_mismatch"),("setlstat","N","processor_review"),
                ("retref","123456789013","unmatched")):
            self.batch["txns"]=[{**self.txn,key:value}]
            self.assertEqual(self.report()["rows"][0]["match"],expected)

    def test_duplicate_reference(self):
        self.batch["txns"]=[self.txn,self.txn]
        with self.assertRaises(ValueError):
            self.report()

    def test_wrong_merchant_or_batch(self):
        for key,value in (("merchid","999"),("batchid","999")):
            self.gateway.settlement_batch.return_value=[{**self.batch,key:value}]
            with self.assertRaises(ValueError):
                self.report()

    def test_environment_isolation(self):
        self.assertEqual(self.report("production")["rows"][0]["match"],"unmatched")

    def test_no_batches(self):
        self.gateway.settlement_batch.return_value=[]
        self.assertEqual(self.report()["transaction_count"],0)

    def test_refund_matches_signed_amount(self):
        self.db.execute("INSERT INTO gateway_reversals VALUES(?,?,?,?,?,'verified',?,?,?)",
            ("refund1",self.key,"1","refund",1000,"123456789013",attempts.now(),attempts.now()))
        self.db.commit()
        self.batch["txns"].append({"retref":"123456789013","setlamount":"-10.00","setlstat":"Y","salesdoc":"refund1"})
        result=self.report()
        self.assertEqual(result["matched_count"],2)
        self.assertEqual(result["net_cents"],0)
