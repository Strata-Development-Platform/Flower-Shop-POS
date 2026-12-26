import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from app import gateway_attempts as attempts, gateway_reversals, stripe_test_attempts as stripe
from app.stripe_gateway import StripeUncertain


class StripeAttemptTest(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory())
        self.path=Path(self.tmp)/'test.db'
        with self.connect() as db:attempts.initialize(db);db.execute(gateway_reversals.SCHEMA)
        self.gateway=Mock()
        self.gateway.account_id.return_value='acct_12345678'
        self.gateway.create_intent.return_value={'id':'pi_12345678','client_secret':'pi_12345678_secret_12345678'}
        self.args={'checkout_key':'checkout-key-0001','actor':'1','context_hash':'a'*64,'amount_cents':1000}

    def connect(self):
        return sqlite3.connect(self.path,timeout=10)

    def test_only_the_pos_credit_card_tender_is_allowed_at_the_root(self):
        stripe.validate_checkout({'payment_method':'credit_card','payment':{'method':'credit_card','amount':'12.50'}})
        for invalid in ('pm_test12345678',{'id':'pm_test12345678'},None,'credit_card_offline'):
            with self.assertRaises(ValueError):
                stripe.validate_checkout({'payment_method':invalid})
        with self.assertRaises(ValueError):
            stripe.validate_checkout({'payment':{'payment_method':'credit_card'}})

    def test_checkout_rejects_nested_stripe_and_card_credentials(self):
        for field in ('cvv','card_number','client_secret','payment_method','payment_method_id'):
            with self.subTest(field=field),self.assertRaises(ValueError):
                stripe.validate_checkout({'items':[{'details':{field:'sensitive'}}]})

    def test_invalid_amount_is_rejected_before_reservation_or_provider_call(self):
        with self.connect() as db:
            with self.assertRaises(ValueError):stripe.create(db,self.gateway,**{**self.args,'amount_cents':49})
            self.assertEqual(db.execute('SELECT count(*) FROM gateway_payment_attempts').fetchone()[0],0)
        self.gateway.account_id.assert_not_called()

    def test_concurrent_creation_sends_once_and_never_stores_secret(self):
        def call(_):
            with self.connect() as db:return stripe.create(db,self.gateway,**self.args)
        with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(call,range(4)))
        self.assertEqual(self.gateway.create_intent.call_count,1)
        self.assertEqual(sum(result['client_secret'] is not None for result in results),1)
        with self.connect() as db:
            row=attempts.get(db,results[0]['attempt']['id'])
            self.assertNotIn('secret',str(row))
            self.assertEqual(row['retrieval_ref'],'pi_12345678')

    def test_uncertain_creation_never_resends(self):
        self.gateway.create_intent.side_effect=StripeUncertain('unknown')
        with self.connect() as db:
            first=stripe.create(db,self.gateway,**self.args)
            second=stripe.create(db,self.gateway,**self.args)
        self.assertEqual(first['attempt']['status'],'uncertain')
        self.assertIsNone(second['client_secret'])
        self.assertEqual(self.gateway.create_intent.call_count,1)

    def test_reconcile_requires_matching_verified_stripe_evidence(self):
        with self.connect() as db:
            created=stripe.create(db,self.gateway,**self.args)
            row=created['attempt']
            response={'object':'payment_intent','id':row['retrieval_ref'],'livemode':False,
                'amount':1000,'amount_received':1000,'currency':'usd',
                'metadata':{'pos_attempt':row['id']},'status':'succeeded'}
            self.gateway.retrieve_intent.return_value={**response,'amount':999}
            self.assertEqual(stripe.reconcile(db,self.gateway,row['id'])['status'],'review')
            self.gateway.retrieve_intent.return_value=response
            self.assertEqual(stripe.reconcile(db,self.gateway,row['id'])['status'],'approved')
            self.assertEqual(stripe.reconcile(db,self.gateway,row['id'])['status'],'approved')

    def test_reconcile_rejects_changed_account_without_inquiry(self):
        with self.connect() as db:
            row=stripe.create(db,self.gateway,**self.args)['attempt']
            self.gateway.account_id.return_value='acct_87654321'
            with self.assertRaisesRegex(ValueError,'account'):
                stripe.reconcile(db,self.gateway,row['id'])
            self.gateway.retrieve_intent.assert_not_called()
            self.assertEqual(attempts.get(db,row['id'])['status'],'review')

    def test_cancel_is_reserved_once_and_requires_verified_canceled_status(self):
        with self.connect() as db:
            row=stripe.create(db,self.gateway,**self.args)['attempt']
            pending={'object':'payment_intent','id':row['retrieval_ref'],'livemode':False,
                'amount':1000,'amount_received':0,'currency':'usd',
                'metadata':{'pos_attempt':row['id']},'status':'requires_payment_method'}
            canceled={**pending,'status':'canceled'}
            self.gateway.retrieve_intent.side_effect=[pending,canceled]
            result=stripe.cancel(db,self.gateway,row['id'],'1')
            self.assertEqual(result['status'],'declined')
            self.assertEqual(gateway_reversals.get(db,row['id'])['status'],'verified')
            self.assertEqual(self.gateway.cancel_intent.call_count,1)
            self.assertEqual(stripe.reconcile(db,self.gateway,row['id'])['status'],'declined')

    def test_unknown_cancel_outcome_is_never_resent(self):
        with self.connect() as db:
            row=stripe.create(db,self.gateway,**self.args)['attempt']
            pending={'object':'payment_intent','id':row['retrieval_ref'],'livemode':False,
                'amount':1000,'amount_received':0,'currency':'usd',
                'metadata':{'pos_attempt':row['id']},'status':'requires_payment_method'}
            self.gateway.retrieve_intent.return_value=pending
            self.gateway.cancel_intent.side_effect=StripeUncertain('timeout')
            self.assertEqual(stripe.cancel(db,self.gateway,row['id'],'1')['status'],'review')
            self.assertEqual(gateway_reversals.get(db,row['id'])['status'],'uncertain')
            self.assertEqual(stripe.cancel(db,self.gateway,row['id'],'1')['status'],'review')
            self.assertEqual(self.gateway.cancel_intent.call_count,1)
            self.gateway.retrieve_intent.return_value={**pending,'status':'canceled'}
            self.assertEqual(stripe.reconcile(db,self.gateway,row['id'])['status'],'declined')
            self.assertEqual(gateway_reversals.get(db,row['id'])['status'],'verified')

    def test_cancel_rejects_unmatched_or_partially_received_evidence(self):
        with self.connect() as db:
            row=stripe.create(db,self.gateway,**self.args)['attempt']
            evidence={'object':'payment_intent','id':row['retrieval_ref'],'livemode':False,
                'amount':1000,'amount_received':1,'currency':'usd',
                'metadata':{'pos_attempt':row['id']},'status':'requires_payment_method'}
            self.gateway.retrieve_intent.return_value=evidence
            with self.assertRaises(ValueError):stripe.cancel(db,self.gateway,row['id'],'1')
            self.gateway.cancel_intent.assert_not_called()
