import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from app import gateway_attempts as attempts, stripe_terminal_actions as actions, stripe_test_attempts
from app.stripe_gateway import StripeUncertain


class StripeReaderActionTest(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory())
        self.path=Path(self.tmp)/'actions.db'
        with self.connect() as db:
            attempts.initialize(db)
            actions.initialize(db)
            db.execute('CREATE TABLE registers (id INTEGER PRIMARY KEY, active INTEGER NOT NULL)')
            db.execute('INSERT INTO registers VALUES (1,1)')
        self.gateway=Mock()
        self.gateway.account_id.return_value='acct_12345678'
        self.reader='tmr_12345678'
        self.config={'account_id':'acct_12345678','registers':{'1':self.reader}}
        self.gateway.list_readers.return_value={'readers':[{'id':self.reader,'supported':True,'status':'online'}],'has_more':False}
        self.gateway.process_terminal_intent.return_value={'action_status':'in_progress'}
        self.gateway.create_terminal_intent.return_value={'id':'pi_99999999'}
        self.row=self.create_attempt('checkout-one-0001','pi_12345678')
        self.pending={'object':'payment_intent','id':self.row['retrieval_ref'],'livemode':False,
            'amount':1000,'amount_received':0,'currency':'usd','status':'requires_payment_method',
            'payment_method_types':['card_present'],'capture_method':'automatic',
            'metadata':{'pos_attempt':self.row['id']}}
        self.gateway.retrieve_intent.return_value=self.pending

    def connect(self):
        return sqlite3.connect(self.path,timeout=10)

    def create_attempt(self,key,intent):
        with self.connect() as db:
            row=attempts.prepare(db,checkout_key=key,provider='stripe',merchant='acct_12345678',
                environment='uat',amount_cents=1000,actor='1',context_hash='a'*64)
            attempts.claim(db,row['id'])
            row=attempts.record(db,row['id'],status='review',retrieval_ref=intent)
            db.execute('INSERT INTO stripe_test_terminal_intents VALUES(?,?)',(row['id'],'1'))
            return row

    def send(self,attempt_id=None,register='1'):
        with self.connect() as db:
            return actions.send(db,self.gateway,attempt_id=attempt_id or self.row['id'],actor='1',
                                register_id=register,config=self.config)

    def test_concurrent_calls_reserve_once_and_do_not_treat_reader_ack_as_approval(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.send(),range(4)))
        self.assertEqual(self.gateway.process_terminal_intent.call_count,1)
        self.assertTrue(all(row['status'] in ('sending','review') for row in results))
        with self.connect() as db:
            self.assertEqual(attempts.get(db,self.row['id'])['status'],'review')
            self.assertEqual(actions.get(db,self.row['id'])['status'],'review')

    def test_timeout_never_resends_and_keeps_reader_reserved(self):
        self.gateway.process_terminal_intent.side_effect=StripeUncertain('timeout')
        self.assertEqual(self.send()['status'],'uncertain')
        self.assertEqual(self.send()['status'],'uncertain')
        self.assertEqual(self.gateway.process_terminal_intent.call_count,1)
        other=self.create_attempt('checkout-two-0002','pi_87654321')
        self.gateway.retrieve_intent.return_value={**self.pending,'id':other['retrieval_ref'],'metadata':{'pos_attempt':other['id']}}
        with self.assertRaisesRegex(ValueError,'unresolved'):
            self.send(other['id'])
        self.assertEqual(self.gateway.process_terminal_intent.call_count,1)

    def test_reconcile_needs_verified_test_intent_and_releases_reader(self):
        self.send()
        with self.connect() as db:
            self.gateway.retrieve_intent.return_value={**self.pending,'status':'succeeded','amount_received':999}
            self.assertEqual(actions.reconcile(db,self.gateway,attempt_id=self.row['id'],actor='1')['status'],'review')
            self.gateway.retrieve_intent.return_value={**self.pending,'status':'succeeded','amount_received':1000}
            self.assertEqual(actions.reconcile(db,self.gateway,attempt_id=self.row['id'],actor='1')['status'],'verified')
            self.assertEqual(attempts.get(db,self.row['id'])['status'],'approved')
        other=self.create_attempt('checkout-two-0002','pi_87654321')
        self.gateway.retrieve_intent.return_value={**self.pending,'id':other['retrieval_ref'],'metadata':{'pos_attempt':other['id']}}
        self.assertEqual(self.send(other['id'])['status'],'review')

    def test_rejects_mismatch_before_reader_action(self):
        for change in ({'livemode':True},{'amount':999},{'payment_method_types':['card']},
                       {'metadata':{}},{'amount_received':1}):
            self.gateway.retrieve_intent.return_value={**self.pending,**change}
            with self.assertRaises(ValueError):self.send()
        self.gateway.process_terminal_intent.assert_not_called()
        with self.connect() as db:self.assertIsNone(actions.get(db,self.row['id']))
        self.gateway.account_id.return_value='acct_87654321'
        with self.assertRaises(ValueError):self.send()

    def test_restored_sending_remains_reserved_and_never_replayed(self):
        with self.connect() as db:
            db.execute("INSERT INTO stripe_test_reader_actions VALUES(?,?,?,?,?,'sending',?,?)",
                (self.row['id'],'acct_12345678',self.reader,self.row['retrieval_ref'],'1','now','now'))
        self.assertEqual(self.send()['status'],'sending')
        self.gateway.process_terminal_intent.assert_not_called()

    def test_inactive_register_cannot_start_a_reader_action(self):
        with self.connect() as db:db.execute('UPDATE registers SET active=0 WHERE id=1')
        with self.assertRaisesRegex(ValueError,'no longer active'):self.send()
        self.gateway.process_terminal_intent.assert_not_called()

    def test_terminal_creation_is_reserved_once_and_is_separate_from_online_cards(self):
        args={'checkout_key':'terminal-create-001','actor':'1','context_hash':'c'*64,'amount_cents':1100,
              'register_id':'1','config':self.config}
        def create(_):
            with self.connect() as db:return actions.create_intent(db,self.gateway,**args)
        with ThreadPoolExecutor(max_workers=4) as pool:rows=list(pool.map(create,range(4)))
        self.assertEqual(len({row['id'] for row in rows}),1)
        self.assertEqual(self.gateway.create_terminal_intent.call_count,1)
        with self.connect() as db:
            with self.assertRaisesRegex(ValueError,'terminal'):
                stripe_test_attempts.create(db,self.gateway,checkout_key=args['checkout_key'],actor='1',
                                            context_hash='c'*64,amount_cents=1100)
            with self.assertRaisesRegex(ValueError,'terminal'):
                stripe_test_attempts.reconcile(db,self.gateway,rows[0]['id'])
        self.gateway.create_intent.assert_not_called()

    def test_unknown_terminal_creation_is_never_resent_and_can_attach_only_verified_id(self):
        self.gateway.create_terminal_intent.side_effect=StripeUncertain('timeout')
        args={'checkout_key':'terminal-unknown-01','actor':'1','context_hash':'d'*64,'amount_cents':1000,
              'register_id':'1','config':self.config}
        with self.connect() as db:
            first=actions.create_intent(db,self.gateway,**args)
            self.assertEqual(first['status'],'uncertain')
            self.assertEqual(actions.create_intent(db,self.gateway,**args)['id'],first['id'])
            pending={**self.pending,'id':'pi_99999999','metadata':{'pos_attempt':first['id']}}
            self.gateway.retrieve_intent.return_value={**pending,'livemode':True}
            with self.assertRaises(ValueError):
                actions.recover_intent(db,self.gateway,attempt_id=first['id'],actor='1',intent_id='pi_99999999')
            self.gateway.retrieve_intent.return_value=pending
            recovered=actions.recover_intent(db,self.gateway,attempt_id=first['id'],actor='1',intent_id='pi_99999999')
            self.assertEqual((recovered['status'],recovered['retrieval_ref']),('review','pi_99999999'))
        self.assertEqual(self.gateway.create_terminal_intent.call_count,1)

    def test_terminal_creation_reader_handoff_and_verified_approval(self):
        args={'checkout_key':'terminal-lifecycle-01','actor':'1','context_hash':'e'*64,'amount_cents':1000,
              'register_id':'1','config':self.config}
        with self.connect() as db:
            row=actions.create_intent(db,self.gateway,**args)
            self.assertEqual(row['status'],'review')
            evidence={**self.pending,'id':row['retrieval_ref'],'metadata':{'pos_attempt':row['id']}}
            self.gateway.retrieve_intent.return_value=evidence
            self.assertEqual(actions.send(db,self.gateway,attempt_id=row['id'],actor='1',register_id='1',config=self.config)['status'],'review')
            self.assertEqual(attempts.get(db,row['id'])['status'],'review')
            self.gateway.retrieve_intent.return_value={**evidence,'status':'succeeded','amount_received':1000}
            self.assertEqual(actions.reconcile(db,self.gateway,attempt_id=row['id'],actor='1')['status'],'verified')
            self.assertEqual(attempts.get(db,row['id'])['status'],'approved')


if __name__=='__main__':unittest.main()
