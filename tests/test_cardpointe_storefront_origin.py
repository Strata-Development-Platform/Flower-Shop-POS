import sqlite3
import unittest
from unittest.mock import Mock

from app import cardpointe, gateway_attempts, gateway_production

class StorefrontOriginTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        gateway_attempts.initialize(self.db)
        self.db.execute("CREATE TABLE storefront_payment_sessions(request_key TEXT PRIMARY KEY)")
        self.db.execute("INSERT INTO storefront_payment_sessions VALUES ('storefront-test-001')")
        self.db.commit()
        self.preflight={"ok":True,"charged":False,"saved":False,"checkout_key":"storefront-test-001",
                        "amount_cents":100,"context_hash":"a"*64}
        self.gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
        self.gateway.authorize.return_value={"merchid":"123","retref":"123456789012"}
        def inquiry(ref):
            key=self.db.execute("SELECT id FROM gateway_payment_attempts").fetchone()[0]
            return {"merchid":"123","retref":ref,"orderId":key,"respstat":"A",
                    "amount":"1.00","setlstat":"Queued for Capture"}
        self.gateway.inquire.side_effect=inquiry

    def test_storefront_origin_is_bound_to_session_and_not_resent(self):
        row=gateway_production.reserve_and_authorize(self.db,self.gateway,self.preflight,
            actor="1",token="9000000000000000",expiry="1230",staff_guard=False,ecommerce=True)
        self.assertEqual(row["status"],"approved")
        self.assertIs(self.gateway.authorize.call_args.kwargs["ecommerce"],True)
        again=gateway_production.reserve_and_authorize(self.db,self.gateway,self.preflight,
            actor="1",token="9000000000000000",expiry="1230",staff_guard=False,ecommerce=True)
        self.assertEqual(again["id"],row["id"])
        self.gateway.authorize.assert_called_once()

    def test_origin_mismatch_is_rejected_before_reserving_or_sending(self):
        for key,ecommerce in [("storefront-test-001",False),("staff-checkout-001",True)]:
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError,"origin"):
                    gateway_production.reserve_and_authorize(self.db,self.gateway,
                        {**self.preflight,"checkout_key":key},actor="1",token="9000000000000000",
                        expiry="1230",ecommerce=ecommerce)
        self.gateway.authorize.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM gateway_payment_attempts").fetchone()[0],0)

    def test_gateway_payload_explicitly_marks_only_ecommerce(self):
        gateway=cardpointe.CardPointe("example-uat","123","user","password")
        gateway._request=Mock(return_value={})
        params=dict(token="9000000000000000",cents=100,order_id="test-reference",expiry="1230")
        gateway.authorize(**params)
        self.assertNotIn("ecomind",gateway._request.call_args.args[1])
        gateway.authorize(**params,ecommerce=True)
        self.assertEqual(gateway._request.call_args.args[1]["ecomind"],"E")
        with self.assertRaises(ValueError):
            gateway.authorize(**params,ecommerce="E")
