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

class RecoveryRetentionTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timezone
        from app import gateway_attempts
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        gateway_attempts.initialize(self.db);self.db.execute(drafts.SCHEMA);self.db.commit()
        self.secret=b'synthetic-test-secret-1234567890'
        self.now=datetime(2027,1,1,tzinfo=timezone.utc)

    def add(self,name,status,*,updated='2026-01-01T00:00:00+00:00',actor='7',kind='production'):
        key='checkout-'+name.ljust(16,'x')
        ledger='payments:'+name if status=='posted' else None
        ref='ref-'+name if status in ('approved','posted') else None
        self.db.execute('INSERT INTO gateway_recovery_drafts VALUES(?,?,?,?,?,?,?,?)',
                        (key,'7',2,3,'order','digest',b'ciphertext','2026-01-01T00:00:00+00:00'))
        self.db.execute("""INSERT INTO gateway_payment_attempts
            (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,retrieval_ref,ledger_key,created_at,updated_at)
            VALUES(?,?,'cardpointe','123',?,1000,?,'hash',?,?,?,?,?)""",
            (name,key,kind,actor,status,ref,ledger,'2026-01-01T00:00:00+00:00',updated))
        return key

    def test_review_and_cleanup_preserve_unfinished_ambiguous_and_recent_drafts(self):
        old_posted=self.add('posted','posted');old_declined=self.add('declined','declined')
        kept=[self.add('pending','pending'),self.add('uncertain','uncertain'),self.add('review','review'),
              self.add('approved','approved'),self.add('recent','posted',updated='2026-12-31T00:00:00+00:00'),
              self.add('differentactor','declined',actor='8'),self.add('sandbox','declined',kind='uat')]
        self.db.commit()
        plan=drafts.retention_plan(self.db,self.secret,90,now=self.now)
        self.assertEqual(set(plan['keys']),{old_posted,old_declined})
        self.db.execute('BEGIN IMMEDIATE')
        result=drafts.retention_apply(self.db,self.secret,90,plan['review_hash'],now=self.now)
        self.db.commit()
        self.assertEqual(result['count'],2)
        self.assertEqual({row[0] for row in self.db.execute('SELECT checkout_key FROM gateway_recovery_drafts')},set(kept))
        self.assertEqual(self.db.execute('SELECT count(*) FROM gateway_payment_attempts').fetchone()[0],9)

    def test_cleanup_rejects_stale_review_and_short_period_without_deleting(self):
        key=self.add('posted','posted');self.db.commit()
        with self.assertRaises(ValueError):drafts.retention_plan(self.db,self.secret,89,now=self.now)
        plan=drafts.retention_plan(self.db,self.secret,90,now=self.now)
        self.db.execute('UPDATE gateway_payment_attempts SET updated_at=? WHERE checkout_key=?',
                        ('2026-12-30T00:00:00+00:00',key));self.db.commit()
        self.db.execute('BEGIN IMMEDIATE')
        with self.assertRaisesRegex(ValueError,'changed'):
            drafts.retention_apply(self.db,self.secret,90,plan['review_hash'],now=self.now)
        self.assertEqual(self.db.execute('SELECT count(*) FROM gateway_recovery_drafts').fetchone()[0],1)

    def test_ambiguous_and_missing_attempts_never_qualify(self):
        key=self.add('declined','declined')
        self.db.execute("""INSERT INTO gateway_payment_attempts
            (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
            VALUES('second',?,'cardpointe','123','production',1000,'7','hash','pending','2020-01-01','2020-01-01')""",(key,))
        self.db.execute("INSERT INTO gateway_recovery_drafts VALUES('orphan-checkout-0001','7',2,3,'order','digest',x'00','2020-01-01')")
        self.db.commit()
        self.assertEqual(drafts.retention_plan(self.db,self.secret,90,now=self.now)['count'],0)
