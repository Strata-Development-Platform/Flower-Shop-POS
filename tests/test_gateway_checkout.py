import sqlite3
import unittest
from app import gateway_attempts, gateway_checkout

class CheckoutLinkTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        gateway_attempts.initialize(self.db)
        self.db.execute("""CREATE TABLE payments(id INTEGER PRIMARY KEY, entity_id INTEGER,
            method TEXT, amount REAL, collection_location_id INTEGER, register_id INTEGER)""")
        self.db.commit()
        self.args = dict(payment_id=1, entity_id=7, context_hash="a"*64, checkout_key="checkout",
                         actor="employee", location_id=2, register_id=3, amount_cents=12500)
        self.key = gateway_attempts.prepare(self.db, checkout_key="checkout", actor="employee",
            provider="cardpointe", merchant="123", environment="production", amount_cents=12500,
            context_hash="a"*64)["id"]
        gateway_attempts.claim(self.db,self.key)
        gateway_attempts.record(self.db,self.key,status="approved",retrieval_ref="123456789012")

    def insert(self, amount=125):
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("INSERT INTO payments VALUES (1,7,'credit_card',?,2,3)",(amount,))

    def test_link_and_rollback(self):
        self.insert()
        gateway_checkout.bind_payment(self.db,self.key,**self.args)
        self.db.rollback()
        self.assertEqual(gateway_attempts.get(self.db,self.key)["status"],"approved")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM payments").fetchone()[0],0)
        self.insert()
        gateway_checkout.bind_payment(self.db,self.key,**self.args)
        self.db.commit()
        self.assertEqual(gateway_attempts.get(self.db,self.key)["ledger_key"],"payments:1")

    def test_amount_mismatch(self):
        self.insert(124)
        with self.assertRaises(ValueError):
            gateway_checkout.bind_payment(self.db,self.key,**self.args)
        self.db.rollback()

    def test_context_mismatch(self):
        self.insert()
        with self.assertRaises(ValueError):
            gateway_checkout.bind_payment(self.db,self.key,**dict(self.args,actor="other"))
        self.db.rollback()

    def test_digest_bound_to_register(self):
        args=dict(staff_id=1,location_id=2,register_id=3,amount_cents=12500)
        self.assertNotEqual(gateway_checkout.context_digest({},**args),
            gateway_checkout.context_digest({},**dict(args,register_id=4)))

    def test_validate_approved_checkout(self):
        args = dict(checkout_key="checkout", actor="employee", context_hash="a"*64, amount_cents=12500)
        self.assertEqual(gateway_checkout.validate_approved(self.db,self.key,**args)["id"],self.key)
        for change in ({"amount_cents":12400},{"actor":"other"},{"checkout_key":"other"},{"context_hash":"b"*64}):
            with self.assertRaises(ValueError):
                gateway_checkout.validate_approved(self.db,self.key,**dict(args,**change))
        self.insert()
        gateway_checkout.bind_payment(self.db,self.key,**self.args)
        self.db.commit()
        with self.assertRaises(ValueError):
            gateway_checkout.validate_approved(self.db,self.key,**args)

    def test_sandbox_cannot_link(self):
        self.db.execute("UPDATE gateway_payment_attempts SET environment='uat' WHERE id=?", (self.key,))
        self.db.commit()
        self.insert()
        with self.assertRaises(ValueError):
            gateway_checkout.bind_payment(self.db,self.key,**self.args)
        with self.assertRaises(ValueError):
            gateway_checkout.validate_approved(self.db,self.key,checkout_key="checkout",actor="employee",
                context_hash="a"*64,amount_cents=12500)
        self.db.rollback()
