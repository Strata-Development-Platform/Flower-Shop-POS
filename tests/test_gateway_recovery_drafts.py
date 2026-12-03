import sqlite3
import unittest
from app import gateway_recovery_drafts as drafts

class RecoveryDraftTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.execute(drafts.SCHEMA)
        self.db.execute('BEGIN IMMEDIATE')
        self.addCleanup(self.db.close)
        self.secret=b'synthetic-secret-for-testing-only'
        self.args=dict(key='checkout-test-0001',actor='7',location=2,register=3,kind='order',
                       body={'request_key':'checkout-test-0001','sender_name':'Synthetic Customer'},created_at='2026-12-03')
    def test_encrypted_draft_is_scoped_and_idempotent(self):
        import hashlib
        import json
        drafts.put(self.db,self.secret,**self.args)
        drafts.put(self.db,self.secret,**self.args)
        raw=self.db.execute('SELECT ciphertext FROM gateway_recovery_drafts').fetchone()[0]
        self.assertNotIn(b'Synthetic Customer',raw)
        digest=self.db.execute('SELECT digest FROM gateway_recovery_drafts').fetchone()[0]
        encoded=json.dumps(self.args['body'],sort_keys=True,separators=(',',':')).encode()
        self.assertNotEqual(digest,hashlib.sha256(encoded).hexdigest())
        result=drafts.get(self.db,self.secret,key=self.args['key'],actor='7',location=2,register=3)
        self.assertEqual(result['body'],self.args['body'])
        for actor,location,register in [('8',2,3),('7',4,3),('7',2,4)]:
            with self.assertRaises(LookupError):
                drafts.get(self.db,self.secret,key=self.args['key'],actor=actor,location=location,register=register)
        with self.assertRaises(ValueError):
            drafts.put(self.db,self.secret,**{**self.args,'body':{'request_key':self.args['key'],'sender_name':'Changed'}})
    def test_card_credentials_are_rejected_recursively(self):
        for field in ('token','cvv','card_number','expiry','password','track','raw'):
            with self.subTest(field=field),self.assertRaises(ValueError):
                drafts.put(self.db,self.secret,**{**self.args,'body':{'request_key':self.args['key'],'nested':{field:'sensitive'}}})
        self.assertEqual(self.db.execute('SELECT count(*) FROM gateway_recovery_drafts').fetchone()[0],0)
    def test_modified_ciphertext_or_key_is_rejected(self):
        drafts.put(self.db,self.secret,**self.args)
        with self.assertRaises(ValueError):
            drafts.get(self.db,b'another-synthetic-secret',key=self.args['key'],actor='7',location=2,register=3)
        self.db.execute("UPDATE gateway_recovery_drafts SET ciphertext=x'010203'")
        with self.assertRaises(ValueError):
            drafts.get(self.db,self.secret,key=self.args['key'],actor='7',location=2,register=3)

    def test_draft_rolls_back_with_reservation_and_requires_transaction(self):
        drafts.put(self.db,self.secret,**self.args)
        self.db.rollback()
        self.assertEqual(self.db.execute('SELECT count(*) FROM gateway_recovery_drafts').fetchone()[0],0)
        with self.assertRaisesRegex(ValueError,'reservation transaction'):
            drafts.put(self.db,self.secret,**self.args)

    def test_draft_and_payment_reservation_rollback_together(self):
        from app import gateway_attempts
        self.db.rollback()
        gateway_attempts.initialize(self.db)
        self.db.execute("CREATE TRIGGER fail_attempt BEFORE INSERT ON gateway_payment_attempts BEGIN SELECT RAISE(ABORT,'simulated'); END")
        self.db.commit()
        def save(db,stamp):
            drafts.put(db,self.secret,**{**self.args,'created_at':stamp})
        with self.assertRaises(sqlite3.IntegrityError):
            gateway_attempts.reserve_production(self.db,checkout_key=self.args['key'],merchant='123',amount_cents=1000,
                actor='7',context_hash='a'*64,on_reserve=save)
        self.assertEqual(self.db.execute('SELECT count(*) FROM gateway_recovery_drafts').fetchone()[0],0)
        self.assertEqual(self.db.execute('SELECT count(*) FROM gateway_payment_attempts').fetchone()[0],0)

    def test_gateway_reservation_can_store_draft_without_sending_payment(self):
        from unittest.mock import Mock
        from app import gateway_attempts, gateway_production
        self.db.rollback()
        gateway_attempts.initialize(self.db)
        self.db.commit()
        def save(db,stamp):
            drafts.put(db,self.secret,**{**self.args,'created_at':stamp})
        gateway=Mock(merchant_id='123',base='https://example.cardconnect.com/cardconnect/rest/')
        quote={'ok':True,'charged':False,'saved':False,'checkout_key':self.args['key'],
               'amount_cents':1000,'context_hash':'a'*64}
        result=gateway_production.reserve_and_authorize(self.db,gateway,quote,actor='7',on_reserve=save)
        self.assertEqual(result['status'],'pending')
        self.assertEqual(drafts.get(self.db,self.secret,key=self.args['key'],actor='7',location=2,register=3)['body'],self.args['body'])
        gateway.authorize.assert_not_called()
