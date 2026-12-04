import hashlib
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from app import gateway_attempts, stripe_storefront_test as stripe, storefront_payments
from app.stripe_gateway import StripeUncertain


class StripeStorefrontTest(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory())
        self.path=Path(self.tmp)/'test.db'
        self.key='a'*32
        self.secret='A'*43
        self.sid='cs_test_'+'1'*80
        checkout='{"order":"server-priced"}'
        with self.connect() as db:
            gateway_attempts.initialize(db)
            db.execute(storefront_payments.SCHEMA)
            db.execute(stripe.SCHEMA)
            db.execute('INSERT INTO storefront_payment_sessions VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (self.key,hashlib.sha256(self.secret.encode()).hexdigest(),'client',int(time.time()),int(time.time())+900,
                 1,1,1,hashlib.sha256(checkout.encode()).hexdigest(),checkout,1000))
        self.gateway=Mock()
        self.gateway.account_id.return_value='acct_12345678'
        self.gateway.create_storefront_session.return_value={'id':self.sid,'url':'https://checkout.stripe.com/private'}

    def connect(self):
        db=sqlite3.connect(self.path,timeout=10)
        db.row_factory=sqlite3.Row
        return db

    def create(self):
        with self.connect() as db:
            return stripe.create(db,self.gateway,request_key=self.key,secret=self.secret,return_origin='https://shop.example')

    def test_parallel_creates_reserve_once_and_never_store_checkout_url(self):
        with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(lambda _:self.create(),range(4)))
        self.assertEqual(self.gateway.create_storefront_session.call_count,1)
        self.assertEqual(sum(x['url'] is not None for x in results),1)
        row=next(x['attempt'] for x in results if x['url'])
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT session_id FROM stripe_test_storefront_sessions').fetchone()[0],self.sid)
            self.assertNotIn('private',str(dict(db.execute('SELECT * FROM stripe_test_storefront_sessions').fetchone())))
            self.assertEqual(gateway_attempts.get(db,row['id'])['retrieval_ref'],self.sid)
        self.assertEqual(self.gateway.create_storefront_session.call_args.kwargs['amount_cents'],1000)

    def test_unknown_creation_never_sends_again_and_invalid_secret_cannot_create(self):
        with self.connect() as db:
            with self.assertRaises(LookupError):stripe.create(db,self.gateway,request_key=self.key,secret='B'*43,return_origin='https://shop.example')
        self.gateway.create_storefront_session.side_effect=StripeUncertain('timeout')
        self.assertEqual(self.create()['attempt']['status'],'uncertain')
        self.assertIsNone(self.create()['url'])
        self.assertEqual(self.gateway.create_storefront_session.call_count,1)

    def test_reconciliation_approves_only_matching_stripe_paid_evidence(self):
        row=self.create()['attempt']
        evidence={'object':'checkout.session','id':self.sid,'livemode':False,'mode':'payment','currency':'usd',
            'amount_total':1000,'payment_method_types':['card'],'client_reference_id':row['id'],
            'metadata':{'pos_attempt':row['id']},'status':'complete','payment_status':'paid'}
        with self.connect() as db:
            for change in ({'amount_total':999},{'livemode':True},{'payment_status':'unpaid'},{'metadata':{}}):
                self.gateway.retrieve_storefront_session.return_value={**evidence,**change}
                self.assertEqual(stripe.reconcile(db,self.gateway,request_key=self.key,secret=self.secret)['status'],'review')
            self.gateway.retrieve_storefront_session.return_value=evidence
            self.assertEqual(stripe.reconcile(db,self.gateway,request_key=self.key,secret=self.secret)['status'],'approved')
            self.assertIsNone(gateway_attempts.get(db,row['id'])['ledger_key'])

    def test_wrong_account_or_changed_quote_cannot_be_reconciled(self):
        self.create()
        self.gateway.account_id.return_value='acct_87654321'
        with self.connect() as db:
            with self.assertRaises(ValueError):stripe.reconcile(db,self.gateway,request_key=self.key,secret=self.secret)
        self.gateway.retrieve_storefront_session.assert_not_called()

    def test_resume_retrieves_only_matching_open_stripe_checkout(self):
        row=self.create()['attempt']
        url='https://checkout.stripe.com/c/pay/'+self.sid+'#private'
        evidence={'object':'checkout.session','id':self.sid,'livemode':False,'mode':'payment','currency':'usd',
            'amount_total':1000,'payment_method_types':['card'],'client_reference_id':row['id'],
            'metadata':{'pos_attempt':row['id']},'status':'open','payment_status':'unpaid','url':url}
        self.gateway.retrieve_storefront_session.return_value=evidence
        with self.connect() as db:
            self.assertEqual(stripe.resume(db,self.gateway,request_key=self.key,secret=self.secret)['url'],url)
            self.gateway.retrieve_storefront_session.return_value={**evidence,'url':'https://evil.example/checkout'}
            with self.assertRaises(ValueError):stripe.resume(db,self.gateway,request_key=self.key,secret=self.secret)
        self.assertEqual(self.gateway.create_storefront_session.call_count,1)


if __name__=='__main__':unittest.main()
