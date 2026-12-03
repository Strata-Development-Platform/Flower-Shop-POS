import sqlite3
import unittest
from app import gateway_attempts as attempts


class GatewayAttemptsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        attempts.initialize(self.db)
        self.db.execute("CREATE TABLE ledger (id TEXT PRIMARY KEY)")
        self.db.commit()
        self.addCleanup(self.db.close)

    def prepare(self, **kwargs):
        return attempts.prepare(self.db, **dict({
            "checkout_key": "checkout-1", "provider": "cardpointe",
            "merchant": "12345", "environment": "uat", "amount_cents": 1000,
            "actor": "employee", "context_hash": "a"*64}, **kwargs))

    def test_duplicate_and_claim(self):
        first = self.prepare()
        self.assertEqual(first["id"], self.prepare()["id"])
        self.assertTrue(attempts.claim(self.db, first["id"]))
        self.assertFalse(attempts.claim(self.db, first["id"]))
        self.assertEqual(attempts.unresolved(self.db), [first["id"]])
        with self.assertRaises(ValueError):
            self.prepare(amount_cents=1100)

    def test_uncertain_does_not_allow_resubmission(self):
        key = self.prepare()["id"]
        attempts.claim(self.db,key)
        attempts.record(self.db,key,status="uncertain")
        self.assertEqual(self.prepare()["id"],key)
        self.assertFalse(attempts.claim(self.db,key))

    def test_decline_allows_new_attempt(self):
        key = self.prepare()["id"]
        attempts.claim(self.db,key)
        attempts.record(self.db,key,status="declined")
        self.assertNotEqual(self.prepare()["id"],key)

    def test_atomic_post(self):
        key = self.prepare()["id"]
        attempts.claim(self.db,key)
        attempts.record(self.db,key,status="approved",retrieval_ref="12345")
        def broken(db,row):
            db.execute("INSERT INTO ledger VALUES (?)",(row["id"],))
            raise RuntimeError("simulated failure")
        with self.assertRaises(RuntimeError):
            attempts.post(self.db,key,ledger_writer=broken)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ledger").fetchone()[0],0)
        self.assertEqual(attempts.get(self.db,key)["status"],"approved")
        def writer(db,row):
            db.execute("INSERT INTO ledger VALUES (?)",(row["id"],))
            return row["id"]
        attempts.post(self.db,key,ledger_writer=writer)
        attempts.post(self.db,key,ledger_writer=writer)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ledger").fetchone()[0],1)
        self.assertEqual(attempts.get(self.db,key)["status"],"posted")

    def test_approval_requires_reference(self):
        key = self.prepare()["id"]
        attempts.claim(self.db,key)
        with self.assertRaises(ValueError):
            attempts.record(self.db,key,status="approved")

    def test_unapproved_cannot_post(self):
        key = self.prepare()["id"]
        with self.assertRaises(ValueError):
            attempts.post(self.db,key,ledger_writer=lambda *_: "invalid")

    def test_uat_reservation_is_idempotent_after_decline(self):
        self.db.execute("CREATE TABLE checkout_requests(request_key TEXT PRIMARY KEY)")
        self.db.commit()
        args = dict(checkout_key="checkout-test-0001", merchant="12345",
                    amount_cents=1000, actor="1", context_hash="a"*64)
        first = attempts.reserve_uat(self.db, **args)
        attempts.claim(self.db,first["id"])
        attempts.record(self.db,first["id"],status="declined")
        self.assertEqual(attempts.reserve_uat(self.db,**args)["id"], first["id"])
        with self.assertRaises(ValueError):
            attempts.reserve_uat(self.db,**dict(args,actor="2"))

    def test_uat_cannot_reserve_completed_checkout(self):
        self.db.execute("CREATE TABLE checkout_requests(request_key TEXT PRIMARY KEY)")
        self.db.execute("INSERT INTO checkout_requests VALUES ('checkout-test-0001')")
        self.db.commit()
        with self.assertRaises(ValueError):
            attempts.reserve_uat(self.db,checkout_key="checkout-test-0001",
                merchant="12345",amount_cents=1000,actor="1",context_hash="a"*64)
