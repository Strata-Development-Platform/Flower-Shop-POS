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

    def test_sandbox_link_requires_explicit_environment_and_rolls_back(self):
        self.db.execute("UPDATE gateway_payment_attempts SET environment='uat' WHERE id=?", (self.key,))
        self.db.commit()
        args=dict(checkout_key='checkout',actor='employee',context_hash='a'*64,amount_cents=12500)
        self.assertEqual(gateway_checkout.validate_approved(self.db,self.key,environment='uat',**args)['id'],self.key)
        self.insert()
        with self.assertRaises(ValueError):
            gateway_checkout.bind_payment(self.db,self.key,**self.args)
        gateway_checkout.bind_payment(self.db,self.key,environment='uat',**self.args)
        self.db.rollback()
        self.assertEqual(gateway_attempts.get(self.db,self.key)['status'],'approved')
        self.insert()
        gateway_checkout.bind_payment(self.db,self.key,environment='uat',**self.args)
        self.db.commit()
        self.assertEqual(gateway_attempts.get(self.db,self.key)['ledger_key'],'payments:1')

    def test_order_removal_requires_posted_sandbox_refund_evidence(self):
        self.db.execute("UPDATE gateway_payment_attempts SET environment='uat' WHERE id=?", (self.key,))
        self.db.commit()
        self.insert()
        gateway_checkout.bind_payment(self.db,self.key,environment='uat',**self.args)
        self.db.executescript('''CREATE TABLE gateway_refund_intents(attempt_id TEXT,payment_id INTEGER,status TEXT,amount_cents INTEGER,refund_id INTEGER);
            CREATE TABLE checkout_refunds(id INTEGER,payment_id INTEGER,cents INTEGER);''')
        self.assertFalse(gateway_checkout.sandbox_order_fully_refunded(self.db,7))
        self.db.execute('INSERT INTO checkout_refunds VALUES(1,1,12500)')
        self.db.execute("INSERT INTO gateway_refund_intents VALUES(?,1,'verified',12500,1)",(self.key,))
        self.assertFalse(gateway_checkout.sandbox_order_fully_refunded(self.db,7))
        self.db.execute("UPDATE gateway_refund_intents SET status='posted'")
        self.assertTrue(gateway_checkout.sandbox_order_fully_refunded(self.db,7))
        self.db.execute("UPDATE gateway_payment_attempts SET environment='production' WHERE id=?",(self.key,))
        self.assertFalse(gateway_checkout.sandbox_order_fully_refunded(self.db,7))


class CollectionLinkTests(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        gateway_attempts.initialize(self.db)
        self.db.executescript("""CREATE TABLE payments(id INTEGER PRIMARY KEY,entity_id INTEGER,
            method TEXT,amount REAL,collection_location_id INTEGER,register_id INTEGER);
            CREATE TABLE invoice_collections(entity_id INTEGER,cents INTEGER,fee_cents INTEGER,fee_tax_cents INTEGER,
            method TEXT,location_id INTEGER,register_id INTEGER,staff_id INTEGER,account_request_key TEXT,payment_id INTEGER);""")
        self.user=SimpleNamespace(id=1,location=2,register=3)
        self.key="account-test-0001"
        self.quote={"quote_hash":"a"*64,"total_cents":1030,"store_credit_cents":0,
            "allocations":[{"entity_id":7,"cents":600,"fee_cents":18,"fee_tax_cents":0},
                           {"entity_id":8,"cents":400,"fee_cents":12,"fee_tax_cents":0}]}
        digest=gateway_checkout.collection_digest(5,self.key,self.user,self.quote["quote_hash"])
        self.attempt=gateway_attempts.prepare(self.db,checkout_key=self.key,provider="cardpointe",merchant="123",
            environment="production",amount_cents=1030,actor="1",context_hash=digest)["id"]
        gateway_attempts.claim(self.db,self.attempt)
        gateway_attempts.record(self.db,self.attempt,status="approved",retrieval_ref="123456789012")

    def insert(self):
        self.db.execute("BEGIN IMMEDIATE")
        for i,a in enumerate(self.quote["allocations"],1):
            self.db.execute("INSERT INTO payments VALUES(?,?, 'credit_card',?,2,3)",(i,a["entity_id"],a["cents"]/100))
            self.db.execute("INSERT INTO invoice_collections VALUES(?,?,?,?,'credit_card',2,3,1,?,?)",
                (a["entity_id"],a["cents"],a["fee_cents"],a["fee_tax_cents"],self.key,i))

    def bind(self):
        return gateway_checkout.bind_collection(self.db,self.attempt,key=self.key,user=self.user,customer_id=5,quote=self.quote)

    def test_multiple_allocations_link_and_rollback(self):
        self.insert()
        self.assertEqual(self.bind()["ledger_key"],"account:"+self.key)
        self.assertTrue(gateway_checkout.linked_payment(self.db,1))
        self.assertTrue(gateway_checkout.linked_order(self.db,8))
        self.db.rollback()
        self.assertEqual(gateway_attempts.get(self.db,self.attempt)["status"],"approved")
        self.insert()
        self.bind()
        self.db.commit()
        self.assertTrue(gateway_checkout.linked_payment(self.db,2))

    def test_allocation_mismatch_rolls_back(self):
        self.insert()
        self.db.execute("UPDATE invoice_collections SET fee_cents=0 WHERE payment_id=1")
        with self.assertRaises(ValueError):
            self.bind()
        self.db.rollback()

    def test_sandbox_collection_requires_explicit_environment(self):
        self.db.execute("UPDATE gateway_payment_attempts SET environment='uat' WHERE id=?",(self.attempt,))
        self.db.commit()
        self.insert()
        with self.assertRaises(ValueError):
            self.bind()
        result=gateway_checkout.bind_collection(self.db,self.attempt,key=self.key,user=self.user,
            customer_id=5,quote=self.quote,environment='uat')
        self.assertEqual(result['ledger_key'],'account:'+self.key)
        self.db.rollback()
        self.assertEqual(gateway_attempts.get(self.db,self.attempt)['status'],'approved')
