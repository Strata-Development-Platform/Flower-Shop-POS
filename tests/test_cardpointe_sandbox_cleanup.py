import sqlite3
import unittest
from app import cardpointe_sandbox_cleanup as cleanup


class SandboxCleanupTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE gateway_payment_attempts(id TEXT,provider TEXT,environment TEXT,status TEXT,ledger_key TEXT,amount_cents INTEGER,created_at TEXT);
            CREATE TABLE gateway_reversals(attempt_id TEXT,status TEXT,amount_cents INTEGER);
            CREATE TABLE payments(id INTEGER,entity_id INTEGER);
            CREATE TABLE gateway_refund_intents(attempt_id TEXT,payment_id INTEGER,status TEXT,amount_cents INTEGER,refund_id INTEGER);
            CREATE TABLE checkout_refunds(id INTEGER,payment_id INTEGER,cents INTEGER);
            CREATE TABLE refunded_order_removals(entity_id INTEGER);
            INSERT INTO gateway_payment_attempts VALUES('test','cardpointe','uat','posted','payments:4',100,'1');
            INSERT INTO payments VALUES(4,9);
        ''')
        cleanup.initialize(self.db)
        self.db.commit()

    def test_requires_posted_full_refund_and_order_removal(self):
        self.assertEqual({r['reason'] for r in cleanup.blockers(self.db)}, {'refund_payment','remove_order'})
        self.db.execute("INSERT INTO gateway_refund_intents VALUES('test',4,'verified',100,1)")
        self.db.execute('INSERT INTO checkout_refunds VALUES(1,4,100)')
        self.db.execute('INSERT INTO refunded_order_removals VALUES(9)')
        self.assertEqual(cleanup.blockers(self.db)[0]['reason'], 'refund_payment')
        self.db.execute("UPDATE gateway_refund_intents SET status='posted'")
        self.assertEqual(cleanup.blockers(self.db), [])

    def test_unposted_approval_needs_verified_reversal(self):
        self.db.execute("UPDATE gateway_payment_attempts SET status='approved',ledger_key=NULL")
        self.assertEqual(cleanup.blockers(self.db)[0]['reason'], 'resolve_payment')
        self.db.execute("INSERT INTO gateway_reversals VALUES('test','verified',100)")
        self.assertEqual(cleanup.blockers(self.db), [])
        self.db.execute("UPDATE gateway_payment_attempts SET status='uncertain'")
        self.assertEqual(cleanup.blockers(self.db)[0]['reason'], 'resolve_payment')

    def test_switch_requires_refund_and_removal_and_is_transactional(self):
        self.db.execute('BEGIN IMMEDIATE')
        cleanup.switch(self.db,'uat')
        with self.assertRaises(ValueError):
            cleanup.switch(self.db,'production')
        self.db.rollback()
        self.assertEqual(cleanup.mode(self.db),'production')
        self.db.execute('BEGIN IMMEDIATE')
        cleanup.switch(self.db,'uat')
        self.db.execute("INSERT INTO gateway_refund_intents VALUES('test',4,'posted',100,1)")
        self.db.execute('INSERT INTO checkout_refunds VALUES(1,4,100)')
        self.db.execute('INSERT INTO refunded_order_removals VALUES(9)')
        cleanup.switch(self.db,'production')
        self.db.commit()
        self.assertEqual(cleanup.mode(self.db),'production')

    def test_unresolved_production_payment_blocks_sandbox(self):
        self.db.execute("INSERT INTO gateway_payment_attempts VALUES('live','cardpointe','production','uncertain',NULL,100,'2')")
        with self.assertRaises(ValueError):
            cleanup.switch(self.db,'uat')

    def test_outstanding_test_account_credit_blocks_production(self):
        self.db.executescript('''CREATE TABLE cardpointe_test_accounts(customer_id INTEGER);
            CREATE TABLE store_credit_entries(customer_id INTEGER,cents INTEGER);
            INSERT INTO cardpointe_test_accounts VALUES(5);
            INSERT INTO store_credit_entries VALUES(5,100);''')
        self.assertIn('clear_test_account_credit',{r['reason'] for r in cleanup.blockers(self.db)})
        self.db.execute('INSERT INTO store_credit_entries VALUES(5,-100)')
        self.assertNotIn('clear_test_account_credit',{r['reason'] for r in cleanup.blockers(self.db)})
