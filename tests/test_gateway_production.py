import sqlite3
import unittest
from unittest.mock import Mock
from app import gateway_attempts as attempts, gateway_production as production
from app.cardpointe import GatewayUncertain

class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.db.execute("CREATE TABLE checkout_requests(request_key TEXT PRIMARY KEY)")
        self.db.execute("CREATE TABLE account_collection_requests(request_key TEXT PRIMARY KEY)")
        self.db.commit()
        self.gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
        self.preflight={"ok":True,"charged":False,"saved":False,"checkout_key":"production-test-001","amount_cents":1000,"context_hash":"a"*64}
        self.token="9000000000000000"

    def pay(self,**kw):
        return production.reserve_and_authorize(self.db,self.gateway,self.preflight,**dict(actor="1",token=self.token,expiry="0129",**kw))

    def test_reserve_without_charge(self):
        row=production.reserve_and_authorize(self.db,self.gateway,self.preflight,actor="1")
        self.assertEqual(row["status"],"pending")
        self.gateway.authorize.assert_not_called()

    def test_retry_after_timeout_never_resends(self):
        self.gateway.authorize.side_effect=GatewayUncertain("network")
        first=self.pay()
        self.assertEqual(first["status"],"uncertain")
        self.assertEqual(self.pay()["id"],first["id"])
        self.gateway.authorize.assert_called_once()

    def test_uat_endpoint_rejected(self):
        self.gateway.base="https://example-uat.cardconnect.com/cardconnect/rest/"
        with self.assertRaises(ValueError):
            self.pay()
        self.gateway.authorize.assert_not_called()

    def test_existing_native_checkout_rejected(self):
        self.db.execute("INSERT INTO account_collection_requests VALUES(?)",(self.preflight["checkout_key"],))
        self.db.commit()
        with self.assertRaises(ValueError):
            self.pay()
        self.gateway.authorize.assert_not_called()

    def test_actor_and_amount_cannot_change(self):
        production.reserve_and_authorize(self.db,self.gateway,self.preflight,actor="1")
        for actor,amount in (("2",1000),("1",1100)):
            with self.assertRaises(ValueError):
                production.reserve_and_authorize(self.db,self.gateway,{**self.preflight,"amount_cents":amount},actor=actor)
        self.gateway.authorize.assert_not_called()

    def test_declined_reference_never_reused(self):
        row=production.reserve_and_authorize(self.db,self.gateway,self.preflight,actor="1")
        attempts.claim(self.db,row["id"])
        attempts.record(self.db,row["id"],status="declined",retrieval_ref="123456789012")
        self.assertEqual(self.pay()["status"],"declined")
        self.gateway.authorize.assert_not_called()
