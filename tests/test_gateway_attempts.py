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

    def test_staff_recovery_references_exclude_other_staff_uat_and_storefront(self):
        self.db.execute("CREATE TABLE storefront_payment_sessions(request_key TEXT PRIMARY KEY)")
        self.db.commit()
        def reserve(key,actor):
            return attempts.reserve_production(self.db,checkout_key=key,merchant="12345",
                amount_cents=1000,actor=actor,context_hash="a"*64)
        pending=reserve("staff-checkout-001","1")
        uncertain=reserve("staff-checkout-002","1")
        attempts.claim(self.db,uncertain["id"])
        attempts.record(self.db,uncertain["id"],status="uncertain")
        reserve("other-checkout-001","2")
        reserve("online-checkout-01","1")
        declined=reserve("declined-checkout-1","1")
        attempts.claim(self.db,declined["id"])
        attempts.record(self.db,declined["id"],status="declined")
        posted=reserve("posted-checkout-01","1")
        attempts.claim(self.db,posted["id"])
        attempts.record(self.db,posted["id"],status="approved",retrieval_ref="12345")
        attempts.post(self.db,posted["id"],ledger_writer=lambda *_:"payments:1")
        self.db.execute("INSERT INTO storefront_payment_sessions VALUES ('online-checkout-01')")
        self.db.commit()
        self.prepare(actor="1")
        self.assertEqual(attempts.unresolved_staff(self.db,"1"),[
            {"reference":pending["checkout_key"],"status":"pending"},
            {"reference":uncertain["checkout_key"],"status":"uncertain"}])
        self.assertEqual([row["reference"] for row in attempts.unresolved_staff(self.db,"2")],["other-checkout-001"])

    def test_staff_reservation_blocks_new_reference_until_prior_resolved(self):
        base=dict(merchant="12345",amount_cents=1000,actor="1",context_hash="a"*64,staff_guard=True)
        first=attempts.reserve_production(self.db,checkout_key="staff-checkout-001",**base)
        self.assertEqual(attempts.reserve_production(self.db,checkout_key="staff-checkout-001",**base)["id"],first["id"])
        with self.assertRaises(attempts.StaffPaymentUnresolved) as blocked:
            attempts.reserve_production(self.db,checkout_key="staff-checkout-002",**base)
        self.assertEqual(blocked.exception.reference,"staff-checkout-001")
        self.assertEqual(self.db.execute("SELECT count(*) FROM gateway_payment_attempts").fetchone()[0],1)
        attempts.claim(self.db,first["id"])
        attempts.record(self.db,first["id"],status="declined")
        self.assertEqual(attempts.reserve_production(self.db,checkout_key="staff-checkout-002",**base)["status"],"pending")

    def test_unresolved_storefront_payment_does_not_block_staff(self):
        self.db.execute("CREATE TABLE storefront_payment_sessions(request_key TEXT PRIMARY KEY)")
        self.db.commit()
        base=dict(merchant="12345",amount_cents=1000,actor="1",context_hash="a"*64)
        attempts.reserve_production(self.db,checkout_key="online-checkout-01",**base)
        self.db.execute("INSERT INTO storefront_payment_sessions VALUES ('online-checkout-01')")
        self.db.commit()
        self.assertEqual(attempts.reserve_production(self.db,checkout_key="staff-checkout-001",staff_guard=True,**base)["status"],"pending")

    def test_guard_rejects_charging_an_existing_pending_reference_if_another_is_unresolved(self):
        base=dict(merchant="12345",amount_cents=1000,actor="1",context_hash="a"*64)
        first=attempts.reserve_production(self.db,checkout_key="staff-checkout-001",**base)
        attempts.reserve_production(self.db,checkout_key="staff-checkout-002",**base)
        with self.assertRaises(attempts.StaffPaymentUnresolved) as blocked:
            attempts.reserve_production(self.db,checkout_key="staff-checkout-002",staff_guard=True,**base)
        self.assertEqual(blocked.exception.reference,first["checkout_key"])
        self.assertEqual(attempts.reserve_production(self.db,checkout_key="other-checkout-001",
            staff_guard=True,**{**base,"actor":"2"})["status"],"pending")

    def test_simultaneous_staff_reservations_create_only_one_attempt(self):
        from concurrent.futures import ThreadPoolExecutor
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from threading import Barrier
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"concurrent.db"
            with sqlite3.connect(path) as db:
                attempts.initialize(db)
            start=Barrier(2)
            def reserve(key):
                with sqlite3.connect(path,timeout=5) as db:
                    start.wait()
                    try:
                        attempts.reserve_production(db,checkout_key=key,merchant="12345",amount_cents=1000,
                            actor="1",context_hash="a"*64,staff_guard=True)
                        return "reserved"
                    except attempts.StaffPaymentUnresolved:
                        return "blocked"
            with ThreadPoolExecutor(max_workers=2) as pool:
                result=list(pool.map(reserve,["staff-checkout-001","staff-checkout-002"]))
            self.assertCountEqual(result,["reserved","blocked"])
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM gateway_payment_attempts").fetchone()[0],1)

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
