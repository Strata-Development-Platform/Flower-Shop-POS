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
