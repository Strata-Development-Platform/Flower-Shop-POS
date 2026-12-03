import sqlite3
import unittest
from unittest.mock import Mock
from app import gateway_attempts as attempts,gateway_reversals as reversals,gateway_funding as funding

class FundingTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.db.execute(reversals.SCHEMA)
        self.db.commit()
        key=attempts.prepare(self.db,checkout_key="test",provider="cardpointe",merchant="123",
            environment="uat",amount_cents=1000,actor="1",context_hash="a"*64)["id"]
        attempts.claim(self.db,key)
        attempts.record(self.db,key,status="approved",retrieval_ref="123456789012")
        self.gateway=Mock(merchant_id="123")
        self.data={"merchid":"123","fundingdate":"2026-12-01","currentPageSize":1,"perPageSize":100,
            "pageNumber":1,"fundings":[{**{field:"0" for field in funding.FUNDING_FIELDS},
                "currency":"USD","netsales":"10","fee":"-0.30","totalfunding":"9.70",
                "ddanumber":"sensitive-account","abanumber":"sensitive-routing"}],
            "txns":[{"retref":"123456789012","currency":"USD","type":"SALE","status":"Processed",
                "amount":"10.00","cardnumber":"sensitive-card"}]}
        self.gateway.funding.return_value=self.data

    def test_redacted_read_only_comparison(self):
        before=self.db.total_changes
        result=funding.report(self.db,self.gateway,"uat","2026-12-01",1,970)
        self.assertEqual(result["bank_difference_cents"],0)
        self.assertEqual(result["rows"][0]["match"],"matched")
        self.assertNotIn("sensitive",str(result))
        self.assertFalse(result["bank_funding_verified"])
        self.assertEqual(self.db.total_changes,before)

    def test_wrong_merchant_rejected(self):
        self.data["merchid"]="456"
        with self.assertRaises(ValueError):
            funding.report(self.db,self.gateway,"uat","2026-12-01",1)

    def test_amount_mismatch(self):
        self.data["txns"][0]["amount"]="11.00"
        self.assertEqual(funding.report(self.db,self.gateway,"uat","2026-12-01",1)["rows"][0]["match"],"amount_mismatch")
