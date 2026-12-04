import io
import json
import unittest
from unittest.mock import Mock
from urllib.error import URLError

from app.stripe_gateway import StripeTestGateway, StripeUncertain, verify_test_intent, verify_terminal_test_intent, verify_test_checkout_session


class StripeGatewayTest(unittest.TestCase):
    def setUp(self):
        self.gateway=StripeTestGateway('sk_test_12345678')
        self.attempt='a'*32
        self.intent='pi_1234567890'
        self.response={'object':'payment_intent','id':self.intent,'livemode':False,
            'amount':1000,'amount_received':1000,'currency':'usd',
            'metadata':{'pos_attempt':self.attempt},'status':'succeeded'}

    def test_rejects_live_key_and_uses_idempotent_test_intent(self):
        with self.assertRaises(ValueError):StripeTestGateway('sk_live_12345678')
        created={**self.response,'status':'requires_payment_method','amount_received':0,
                 'client_secret':self.intent+'_secret_12345678','unexpected_sensitive':'do not expose'}
        response=io.BytesIO(json.dumps(created).encode())
        self.gateway._opener=Mock()
        self.gateway._opener.open.return_value.__enter__=Mock(return_value=response)
        self.gateway._opener.open.return_value.__exit__=Mock(return_value=False)
        result=self.gateway.create_intent(amount_cents=1000,attempt_id=self.attempt)
        self.assertEqual(set(result),{'id','client_secret'})
        request=self.gateway._opener.open.call_args.args[0]
        self.assertEqual(request.full_url,'https://api.stripe.com/v1/payment_intents')
        self.assertEqual(request.get_header('Idempotency-key'),'pos_test_'+self.attempt)
        self.assertIn(b'payment_method_types%5B%5D=card',request.data)
        self.assertNotIn(b'confirm=true',request.data)

    def test_unverified_evidence_never_approves(self):
        kw={'intent_id':self.intent,'attempt_id':self.attempt,'amount_cents':1000}
        self.assertEqual(verify_test_intent(self.response,**kw),'approved')
        for change in ({'livemode':True},{'amount':999},{'amount_received':999},
                       {'currency':'cad'},{'metadata':{}},{'status':'requires_action'}):
            self.assertEqual(verify_test_intent({**self.response,**change},**kw),'review')
        self.assertEqual(verify_test_intent({**self.response,'status':'canceled','amount_received':0},**kw),'canceled')
        self.assertEqual(verify_test_intent({**self.response,'status':'canceled','amount_received':1},**kw),'review')

    def test_mismatched_creation_never_exposes_client_secret(self):
        bad={**self.response,'status':'requires_payment_method','livemode':True,
             'client_secret':self.intent+'_secret_12345678'}
        self.gateway._request=Mock(return_value=bad)
        with self.assertRaises(StripeUncertain) as error:
            self.gateway.create_intent(amount_cents=1000,attempt_id=self.attempt)
        self.assertNotIn(bad['client_secret'],str(error.exception))

    def test_transport_error_does_not_expose_credentials(self):
        self.gateway._opener=Mock()
        self.gateway._opener.open.side_effect=URLError('private response')
        with self.assertRaises(StripeUncertain) as err:self.gateway.retrieve_intent(self.intent)
        self.assertNotIn('sk_test',str(err.exception))
        self.assertNotIn('private response',str(err.exception))

    def test_test_cancel_uses_stable_reference_and_discards_response(self):
        self.gateway._request=Mock(return_value={'client_secret':'must not escape'})
        self.assertIsNone(self.gateway.cancel_intent(self.intent,attempt_id=self.attempt))
        self.gateway._request.assert_called_once_with('payment_intents/'+self.intent+'/cancel',
            data={},idempotency_key='pos_cancel_'+self.attempt)
        with self.assertRaises(ValueError):self.gateway.cancel_intent('../other',attempt_id=self.attempt)

    def test_reader_discovery_is_test_only_and_redacts_device_details(self):
        reader={'id':'tmr_12345678','object':'terminal.reader','livemode':False,
                'label':'Counter','device_type':'simulated_wisepos_e','status':'online',
                'serial_number':'private-serial','ip_address':'192.0.2.1'}
        self.gateway._request=Mock(return_value={'object':'list','has_more':True,'data':[reader]})
        result=self.gateway.list_readers()
        self.assertTrue(result['has_more'])
        self.assertEqual(result['readers'][0]['label'],'Counter')
        self.assertTrue(result['readers'][0]['supported'])
        self.assertNotIn('private-serial',str(result))
        self.assertNotIn('192.0.2.1',str(result))
        self.gateway._request.return_value={'object':'list','has_more':False,'data':[{**reader,'livemode':True}]}
        with self.assertRaises(StripeUncertain):self.gateway.list_readers()

    def test_terminal_intent_creation_is_card_present_test_only_and_redacted(self):
        created={**self.response,'status':'requires_payment_method','amount_received':0,
                 'payment_method_types':['card_present'],'client_secret':'do not expose'}
        self.gateway._request=Mock(return_value=created)
        self.assertEqual(self.gateway.create_terminal_intent(amount_cents=1000,attempt_id=self.attempt),{'id':self.intent})
        args=self.gateway._request.call_args
        self.assertEqual(args.kwargs['data']['allowed_payment_method_types[]'],'card_present')
        self.assertEqual(args.kwargs['data']['capture_method'],'automatic')
        self.assertEqual(args.kwargs['idempotency_key'],'pos_terminal_'+self.attempt)
        for bad in ({'livemode':True},{'amount':999},{'payment_method_types':['card']},
                    {'metadata':{}},{'status':'succeeded'}):
            self.gateway._request.return_value={**created,**bad}
            with self.assertRaises(StripeUncertain):
                self.gateway.create_terminal_intent(amount_cents=1000,attempt_id=self.attempt)
        with self.assertRaises(ValueError):self.gateway.create_terminal_intent(amount_cents=True,attempt_id=self.attempt)

    def test_reader_handoff_acknowledges_action_without_approving_payment(self):
        reader='tmr_1234567890'
        result={'object':'terminal.reader','livemode':False,'id':reader,'serial_number':'private',
                'action':{'type':'process_payment_intent','status':'in_progress',
                          'process_payment_intent':{'payment_intent':self.intent}}}
        self.gateway._request=Mock(return_value=result)
        value=self.gateway.process_terminal_intent(reader_id=reader,intent_id=self.intent,attempt_id=self.attempt)
        self.assertEqual(value,{'action_status':'in_progress'})
        self.gateway._request.assert_called_once_with('terminal/readers/'+reader+'/process_payment_intent',
            data={'payment_intent':self.intent},idempotency_key='pos_reader_'+self.attempt)
        for change in ({'livemode':True},{'id':'tmr_different'}, {'action':None},
                       {'action':{**result['action'],'process_payment_intent':{'payment_intent':'pi_different'}}}):
            self.gateway._request.return_value={**result,**change}
            with self.assertRaises(StripeUncertain):
                self.gateway.process_terminal_intent(reader_id=reader,intent_id=self.intent,attempt_id=self.attempt)
        self.gateway._request.return_value={**result,'action':{**result['action'],'status':'succeeded'}}
        self.assertEqual(self.gateway.process_terminal_intent(reader_id=reader,intent_id=self.intent,attempt_id=self.attempt),
                         {'action_status':'succeeded'})
        with self.assertRaises(ValueError):
            self.gateway.process_terminal_intent(reader_id='../readers',intent_id=self.intent,attempt_id=self.attempt)

    def test_terminal_approval_requires_matching_card_present_evidence(self):
        evidence={**self.response,'payment_method_types':['card_present'],'capture_method':'automatic'}
        kw={'intent_id':self.intent,'attempt_id':self.attempt,'amount_cents':1000}
        self.assertEqual(verify_terminal_test_intent(evidence,**kw),'approved')
        for change in ({'payment_method_types':['card']},{'capture_method':'manual'},
                       {'amount_received':0},{'livemode':True},{'metadata':{}}):
            self.assertEqual(verify_terminal_test_intent({**evidence,**change},**kw),'review')

    def test_reader_cancel_uses_stable_reference_without_exposing_response(self):
        self.gateway._request=Mock(return_value={'serial_number':'sensitive'})
        self.assertIsNone(self.gateway.cancel_reader_action('tmr_12345678',attempt_id=self.attempt))
        self.gateway._request.assert_called_once_with('terminal/readers/tmr_12345678/cancel_action',
            data={},idempotency_key='pos_reader_cancel_'+self.attempt)
        with self.assertRaises(ValueError):self.gateway.cancel_reader_action('../other',attempt_id=self.attempt)

    def test_storefront_checkout_is_card_only_and_bound_to_reviewed_amount(self):
        sid='cs_test_1234567890'
        session={'object':'checkout.session','id':sid,'livemode':False,'mode':'payment','currency':'usd',
            'amount_total':1000,'payment_method_types':['card'],'client_reference_id':self.attempt,
            'metadata':{'pos_attempt':self.attempt},'status':'open','payment_status':'unpaid',
            'url':'https://checkout.stripe.com/c/pay/'+sid+'#private-session'}
        self.gateway._request=Mock(return_value=session)
        result=self.gateway.create_storefront_session(amount_cents=1000,attempt_id=self.attempt,return_origin='https://shop.example')
        self.assertEqual(result,{'id':sid,'url':session['url']})
        args=self.gateway._request.call_args.kwargs
        self.assertEqual(args['data']['payment_method_types[]'],'card')
        self.assertEqual(args['data']['line_items[0][price_data][unit_amount]'],'1000')
        self.assertEqual(args['idempotency_key'],'pos_checkout_'+self.attempt)
        self.assertNotIn(self.attempt,args['data']['success_url'])
        for bad in ({'livemode':True},{'amount_total':999},{'payment_method_types':['card','cashapp']},
                    {'url':'https://checkout.stripe.com.evil.example/c/pay/'+sid},
                    {'url':'https://checkout.stripe.com/c/pay/'+sid+'evil'},{'client_reference_id':'wrong'}):
            self.gateway._request.return_value={**session,**bad}
            with self.assertRaises(StripeUncertain):
                self.gateway.create_storefront_session(amount_cents=1000,attempt_id=self.attempt,return_origin='https://shop.example')
        for origin in ('http://shop.example','https://user@shop.example','https://shop.example/path','https://shop.example?token=x'):
            with self.assertRaises(ValueError):
                self.gateway.create_storefront_session(amount_cents=1000,attempt_id=self.attempt,return_origin=origin)

    def test_storefront_paid_requires_matching_server_retrieved_session(self):
        sid='cs_test_1234567890'
        evidence={'object':'checkout.session','id':sid,'livemode':False,'mode':'payment','currency':'usd',
            'amount_total':1000,'payment_method_types':['card'],'client_reference_id':self.attempt,
            'metadata':{'pos_attempt':self.attempt},'status':'complete','payment_status':'paid'}
        kw={'session_id':sid,'attempt_id':self.attempt,'amount_cents':1000}
        self.assertEqual(verify_test_checkout_session(evidence,**kw),'paid')
        for bad in ({'payment_status':'unpaid'},{'status':'open'},{'amount_total':999},
                    {'livemode':True},{'metadata':{}},{'payment_method_types':['cashapp']}):
            self.assertEqual(verify_test_checkout_session({**evidence,**bad},**kw),'review')
        self.assertEqual(verify_test_checkout_session({**evidence,'status':'expired','payment_status':'unpaid'},**kw),'expired')
