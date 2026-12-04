import sqlite3
import unittest
from unittest.mock import Mock

from app import gateway_attempts, gateway_reversals, stripe_pos_test


class StripePOSTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        gateway_attempts.initialize(self.db)
        self.db.execute(gateway_reversals.SCHEMA)
        self.db.commit()
        self.gateway=Mock()
        self.gateway.account_id.return_value='acct_12345678'
        self.gateway.create_intent.return_value={'id':'pi_12345678','client_secret':'pi_12345678_secret_12345678'}
        self.preflight={'ok':True,'charged':False,'saved':False,'checkout_key':'pos-checkout-0001',
                        'context_hash':'a'*64,'amount_cents':1250}

    def test_rejects_untrusted_or_changed_preflight_before_stripe(self):
        for change in ({'ok':False},{'charged':True},{'saved':True},{'amount_cents':True},
                       {'context_hash':'bad'},{'checkout_key':'short'}):
            with self.assertRaises(ValueError):
                stripe_pos_test.create(self.db,self.gateway,preflight={**self.preflight,**change},actor='1')
        with self.assertRaises(ValueError):
            stripe_pos_test.create(self.db,self.gateway,preflight=self.preflight,actor='invalid')
        self.gateway.account_id.assert_not_called()

    def test_duplicate_create_and_changed_pos_context_cannot_charge_again(self):
        first=stripe_pos_test.create(self.db,self.gateway,preflight=self.preflight,actor='1')
        self.assertEqual(first['attempt']['status'],'review')
        again=stripe_pos_test.create(self.db,self.gateway,preflight=self.preflight,actor='1')
        self.assertIsNone(again['client_secret'])
        with self.assertRaises(ValueError):
            stripe_pos_test.create(self.db,self.gateway,preflight={**self.preflight,'amount_cents':1300},actor='1')
        self.gateway.create_intent.assert_called_once()

    def test_reconciliation_requires_original_staff_and_checkout_evidence(self):
        row=stripe_pos_test.create(self.db,self.gateway,preflight=self.preflight,actor='1')['attempt']
        evidence={'object':'payment_intent','id':row['retrieval_ref'],'livemode':False,'amount':1250,
                  'amount_received':1250,'currency':'usd','metadata':{'pos_attempt':row['id']},'status':'succeeded'}
        self.gateway.retrieve_intent.return_value=evidence
        with self.assertRaises(ValueError):
            stripe_pos_test.reconcile(self.db,self.gateway,preflight=self.preflight,actor='2',attempt_id=row['id'])
        with self.assertRaises(ValueError):
            stripe_pos_test.reconcile(self.db,self.gateway,preflight={**self.preflight,'context_hash':'b'*64},actor='1',attempt_id=row['id'])
        self.gateway.retrieve_intent.assert_not_called()
        result=stripe_pos_test.reconcile(self.db,self.gateway,preflight=self.preflight,actor='1',attempt_id=row['id'])
        self.assertEqual(result['status'],'approved')
        self.assertIsNone(result['ledger_key'])


if __name__=='__main__':unittest.main()
