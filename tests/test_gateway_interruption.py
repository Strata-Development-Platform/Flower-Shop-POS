import sqlite3
import unittest
from app import gateway_attempts as attempts

class InterruptedSenderTests(unittest.TestCase):
    def test_interrupted_sender_is_never_claimable_again(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        attempts.initialize(db)
        row=attempts.prepare(db,checkout_key="interrupted-test",provider="cardpointe",
            merchant="123",environment="production",amount_cents=500,actor="1",context_hash="a"*64)
        self.assertTrue(attempts.claim(db,row["id"]))
        self.assertEqual(attempts.recover_interrupted_sender(db,row["id"])["status"],"uncertain")
        self.assertFalse(attempts.claim(db,row["id"]))
        self.assertEqual(attempts.recover_interrupted_sender(db,row["id"])["status"],"uncertain")

    def test_pending_sender_is_not_reclassified(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        attempts.initialize(db)
        row=attempts.prepare(db,checkout_key="pending-test",provider="cardpointe",
            merchant="123",environment="production",amount_cents=500,actor="1",context_hash="a"*64)
        self.assertEqual(attempts.recover_interrupted_sender(db,row["id"])["status"],"pending")
