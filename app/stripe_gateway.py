"""Stripe test-mode PaymentIntent transport. Not connected to checkout or live payments.

Callers must persist a reservation before creation, retain the PaymentIntent ID,
and reconcile uncertain outcomes. Never log or persist returned client secrets.
"""
import json
import re
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


class StripeUncertain(RuntimeError):
    """Stripe may have received a request; resolve the original reference."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class StripeTestGateway:
    """Explicitly test-only transport; does not expose PAN or confirm payments."""
    def __init__(self, secret_key, *, timeout=30, connected_account=None):
        if not isinstance(secret_key,str) or not re.fullmatch(r'(?:sk|rk)_test_[A-Za-z0-9]{8,200}',secret_key):
            raise ValueError('A Stripe test secret key is required.')
        if connected_account is not None and (not isinstance(connected_account,str)
                or not re.fullmatch(r'acct_[A-Za-z0-9]{8,128}',connected_account)):
            raise ValueError('Invalid connected account.')
        self.connected_account=connected_account
        self._secret=secret_key
        self._opener=build_opener(_NoRedirect())
        self.timeout=timeout

    def _request(self, path, *, data=None, idempotency_key=None, v2=False):
        headers={'Authorization':'Bearer '+self._secret,'Accept':'application/json',
                 'Stripe-Version':'2026-12-16.endive'}
        if self.connected_account:
            if v2:
                raise ValueError('Account setup requires platform authentication.')
            headers['Stripe-Account']=self.connected_account
        if idempotency_key is not None:
            if not re.fullmatch(r'[A-Za-z0-9_-]{16,80}',idempotency_key):
                raise ValueError('Invalid request reference.')
            headers['Idempotency-Key']=idempotency_key
        body=None if data is None else urlencode(data).encode('ascii')
        if body is not None:
            headers['Content-Type']='application/x-www-form-urlencoded'
        if v2:
            body=json.dumps(data).encode('utf-8')
            headers['Content-Type']='application/json'
        base='https://api.stripe.com/v2/' if v2 else 'https://api.stripe.com/v1/'
        req=Request(base+path,data=body,headers=headers,method='GET' if body is None else 'POST')
        try:
            with self._opener.open(req,timeout=self.timeout) as response:
                raw=response.read(1048577)
            if len(raw)>1048576:
                raise ValueError('Oversized response.')
            result=json.loads(raw)
            if not isinstance(result,dict):
                raise ValueError('Unexpected response.')
            return result
        except (URLError,OSError,ValueError):
            raise StripeUncertain('Stripe response could not be verified.') from None

    def create_intent(self, *, amount_cents, attempt_id):
        if type(amount_cents) is not int or not 50<=amount_cents<=99999999:
            raise ValueError('Invalid test payment amount.')
        if not isinstance(attempt_id,str) or not re.fullmatch(r'[a-f0-9]{32}',attempt_id):
            raise ValueError('Invalid payment attempt.')
        result=self._request('payment_intents',data={'amount':str(amount_cents),'currency':'usd',
            'payment_method_types[]':'card','metadata[pos_attempt]':attempt_id},
            idempotency_key='pos_test_'+attempt_id)
        intent=result.get('id')
        secret=result.get('client_secret')
        if (not isinstance(intent,str) or not re.fullmatch(r'pi_[A-Za-z0-9]{8,128}',intent)
                or not isinstance(secret,str) or not re.fullmatch(re.escape(intent)+r'_secret_[A-Za-z0-9]{8,200}',secret)
                or result.get('object')!='payment_intent' or result.get('livemode') is not False
                or type(result.get('amount')) is not int or result['amount']!=amount_cents
                or result.get('currency')!='usd' or result.get('status')!='requires_payment_method'
                or not isinstance(result.get('metadata'),dict) or result['metadata'].get('pos_attempt')!=attempt_id):
            raise StripeUncertain('Stripe test payment creation could not be verified.')
        return {'id':intent,'client_secret':secret}

    def create_terminal_intent(self, *, amount_cents, attempt_id):
        """Create a test card-present intent; caller must reserve before calling.

        This low-level operation is not wired to checkout. The caller must store
        its result and must never resend an uncertain creation as a new attempt.
        """
        if type(amount_cents) is not int or not 50<=amount_cents<=99999999:
            raise ValueError('Invalid test payment amount.')
        if not isinstance(attempt_id,str) or not re.fullmatch(r'[a-f0-9]{32}',attempt_id):
            raise ValueError('Invalid payment attempt.')
        result=self._request('payment_intents',data={'amount':str(amount_cents),'currency':'usd',
            'allowed_payment_method_types[]':'card_present','capture_method':'automatic',
            'metadata[pos_attempt]':attempt_id},idempotency_key='pos_terminal_'+attempt_id)
        intent=result.get('id')
        if (not isinstance(intent,str) or not re.fullmatch(r'pi_[A-Za-z0-9]{8,128}',intent)
                or result.get('object')!='payment_intent' or result.get('livemode') is not False
                or type(result.get('amount')) is not int or result['amount']!=amount_cents
                or result.get('currency')!='usd' or result.get('status')!='requires_payment_method'
                or result.get('payment_method_types')!=['card_present']
                or not isinstance(result.get('metadata'),dict) or result['metadata'].get('pos_attempt')!=attempt_id):
            raise StripeUncertain('Stripe test terminal payment creation could not be verified.')
        return {'id':intent}

    def create_storefront_session(self, *, amount_cents, attempt_id, return_origin):
        """Create a Stripe-hosted card checkout; caller reserves the attempt first."""
        if type(amount_cents) is not int or not 50<=amount_cents<=250000:
            raise ValueError('Invalid storefront test payment amount.')
        if not isinstance(attempt_id,str) or not re.fullmatch(r'[a-f0-9]{32}',attempt_id):
            raise ValueError('Invalid payment attempt.')
        if not isinstance(return_origin,str) or len(return_origin)>255:
            raise ValueError('Invalid storefront origin.')
        try:
            origin=urlsplit(return_origin)
            if (origin.scheme!='https' or not origin.hostname or origin.username or origin.password
                    or origin.path or origin.query or origin.fragment or origin.port not in (None,443)
                    or return_origin!='https://'+origin.netloc
                    or not re.fullmatch(r'[A-Za-z0-9.-]+(?::443)?',origin.netloc)):
                raise ValueError('Invalid storefront origin.')
        except ValueError:
            raise ValueError('Invalid storefront origin.') from None
        result=self._request('checkout/sessions',data={'mode':'payment','payment_method_types[]':'card',
            'line_items[0][price_data][currency]':'usd','line_items[0][price_data][unit_amount]':str(amount_cents),
            'line_items[0][price_data][product_data][name]':'Flower shop order',
            'line_items[0][quantity]':'1','client_reference_id':attempt_id,
            'metadata[pos_attempt]':attempt_id,'success_url':return_origin+'/checkout/?stripe=success',
            'cancel_url':return_origin+'/checkout/?stripe=cancel'},idempotency_key='pos_checkout_'+attempt_id)
        session_id=result.get('id')
        url=result.get('url')
        if (not isinstance(session_id,str) or not re.fullmatch(r'cs_test_[A-Za-z0-9]{8,200}',session_id)
                or not valid_test_checkout_url(url,session_id) or verify_test_checkout_session(result,session_id=session_id,
                    attempt_id=attempt_id,amount_cents=amount_cents)!='open'):
            raise StripeUncertain('Stripe test checkout creation could not be verified.')
        return {'id':session_id,'url':url}

    def retrieve_storefront_session(self, session_id):
        if not isinstance(session_id,str) or not re.fullmatch(r'cs_test_[A-Za-z0-9]{8,200}',session_id):
            raise ValueError('Invalid Stripe checkout reference.')
        return self._request('checkout/sessions/'+session_id)

    def process_terminal_intent(self, *, reader_id, intent_id, attempt_id):
        """Hand off once after durable reservation; a response is not approval.

        Callers must verify account, assignment and intent, serialize reader
        access, and reserve the action before calling. Never retry an uncertain
        action without a separate, verified recovery protocol.
        """
        if not isinstance(reader_id,str) or not re.fullmatch(r'tmr_[A-Za-z0-9]{8,128}',reader_id):
            raise ValueError('Invalid Stripe reader reference.')
        if not isinstance(intent_id,str) or not re.fullmatch(r'pi_[A-Za-z0-9]{8,128}',intent_id):
            raise ValueError('Invalid Stripe payment reference.')
        if not isinstance(attempt_id,str) or not re.fullmatch(r'[a-f0-9]{32}',attempt_id):
            raise ValueError('Invalid payment attempt.')
        result=self._request('terminal/readers/'+reader_id+'/process_payment_intent',
            data={'payment_intent':intent_id},idempotency_key='pos_reader_'+attempt_id)
        return verify_test_reader_action(result,reader_id=reader_id,intent_id=intent_id)

    def test_connection(self):
        result=self._request('balance')
        if result.get('object')!='balance' or result.get('livemode') is not False:
            raise StripeUncertain('Stripe test connection could not be verified.')
        return True

    def verified_account(self):
        result=self._request('account')
        account=result.get('id')
        if result.get('object')!='account' or not isinstance(account,str) or not re.fullmatch(r'acct_[A-Za-z0-9]{8,128}',account):
            raise StripeUncertain('Stripe test account could not be verified.')
        if self.connected_account and account!=self.connected_account:
            raise StripeUncertain('Stripe returned a different florist account.')
        return result

    def account_id(self):
        return self.verified_account()['id']

    def list_readers(self):
        """Return non-sensitive, test-mode readers; never initiate a reader action."""
        result=self._request('terminal/readers?limit=100')
        if result.get('object')!='list' or type(result.get('has_more')) is not bool or not isinstance(result.get('data'),list):
            raise StripeUncertain('Stripe test readers could not be verified.')
        supported={'bbpos_wisepos_e','stripe_s700','stripe_s710',
                   'simulated_wisepos_e','simulated_stripe_s700','simulated_stripe_s710'}
        readers=[]
        for item in result['data']:
            if (not isinstance(item,dict) or item.get('object')!='terminal.reader' or item.get('livemode') is not False
                    or not isinstance(item.get('id'),str) or not re.fullmatch(r'tmr_[A-Za-z0-9]{8,128}',item['id'])
                    or not isinstance(item.get('device_type'),str)):
                raise StripeUncertain('Stripe returned an unverified reader.')
            label=item.get('label')
            if not isinstance(label,str) or not label.isprintable() or len(label)>100:
                label='Stripe test reader'
            readers.append({'id':item['id'],'label':label,'type':item['device_type'],
                'status':item.get('status') if item.get('status') in ('online','offline') else 'unknown',
                'supported':item['device_type'] in supported})
        if len({reader['id'] for reader in readers})!=len(readers):
            raise StripeUncertain('Stripe returned duplicate readers.')
        return {'readers':readers,'has_more':result['has_more']}

    def retrieve_intent(self, intent_id):
        if not isinstance(intent_id,str) or not re.fullmatch(r'pi_[A-Za-z0-9]{8,128}',intent_id):
            raise ValueError('Invalid Stripe payment reference.')
        return self._request('payment_intents/'+intent_id+'?expand%5B%5D=latest_charge')

    def retrieve_reader(self, reader_id):
        if not isinstance(reader_id,str) or not re.fullmatch(r'tmr_[A-Za-z0-9]{8,128}',reader_id):
            raise ValueError('Invalid Stripe reader reference.')
        return self._request('terminal/readers/'+reader_id)

    def cancel_reader_action(self, reader_id, *, attempt_id):
        """Caller must reserve and verify the active test action before calling."""
        if not isinstance(reader_id,str) or not re.fullmatch(r'tmr_[A-Za-z0-9]{8,128}',reader_id):
            raise ValueError('Invalid Stripe reader reference.')
        if not isinstance(attempt_id,str) or not re.fullmatch(r'[a-f0-9]{32}',attempt_id):
            raise ValueError('Invalid payment attempt.')
        self._request('terminal/readers/'+reader_id+'/cancel_action',data={},
                      idempotency_key='pos_reader_cancel_'+attempt_id)

    def cancel_intent(self, intent_id, *, attempt_id):
        if not isinstance(intent_id,str) or not re.fullmatch(r'pi_[A-Za-z0-9]{8,128}',intent_id):
            raise ValueError('Invalid Stripe payment reference.')
        if not isinstance(attempt_id,str) or not re.fullmatch(r'[a-f0-9]{32}',attempt_id):
            raise ValueError('Invalid payment attempt.')
        self._request('payment_intents/'+intent_id+'/cancel',data={},idempotency_key='pos_cancel_'+attempt_id)


def verify_test_reader_action(response, *, reader_id, intent_id):
    """Return only an action state, never approval or raw reader details."""
    if not isinstance(response,dict) or response.get('object')!='terminal.reader' or response.get('livemode') is not False or response.get('id')!=reader_id:
        raise StripeUncertain('Stripe test reader response could not be verified.')
    action=response.get('action')
    if (not isinstance(action,dict) or action.get('type')!='process_payment_intent'
            or action.get('status') not in ('in_progress','succeeded','failed')
            or not isinstance(action.get('process_payment_intent'),dict)
            or action['process_payment_intent'].get('payment_intent')!=intent_id):
        raise StripeUncertain('Stripe test reader action could not be verified.')
    return {'action_status':action['status']}


def valid_test_checkout_url(url,session_id):
    if not isinstance(url,str) or len(url)>4096 or not isinstance(session_id,str):return False
    try:parsed=urlsplit(url)
    except ValueError:return False
    return parsed.scheme=='https' and parsed.netloc=='checkout.stripe.com' and parsed.path=='/c/pay/'+session_id


def verify_test_checkout_session(response, *, session_id, attempt_id, amount_cents):
    """Classify retrieved hosted checkout evidence without exposing it."""
    if (not isinstance(response,dict) or response.get('object')!='checkout.session'
            or response.get('id')!=session_id or response.get('livemode') is not False
            or response.get('mode')!='payment' or response.get('currency')!='usd'
            or type(response.get('amount_total')) is not int or response['amount_total']!=amount_cents
            or response.get('payment_method_types')!=['card'] or response.get('client_reference_id')!=attempt_id
            or not isinstance(response.get('metadata'),dict) or response['metadata'].get('pos_attempt')!=attempt_id):
        return 'review'
    if response.get('status')=='complete' and response.get('payment_status')=='paid':return 'paid'
    if response.get('status')=='open' and response.get('payment_status')=='unpaid':return 'open'
    if response.get('status')=='expired' and response.get('payment_status')=='unpaid':return 'expired'
    return 'review'


def verify_test_intent(response, *, intent_id, attempt_id, amount_cents):
    """Classify server-retrieved test evidence without retaining raw response."""
    if not isinstance(response,dict) or response.get('object')!='payment_intent':
        return 'review'
    metadata=response.get('metadata')
    if (response.get('id')!=intent_id or response.get('livemode') is not False
            or type(response.get('amount')) is not int or response['amount']!=amount_cents
            or response.get('currency')!='usd' or not isinstance(metadata,dict)
            or metadata.get('pos_attempt')!=attempt_id):
        return 'review'
    if response.get('status')=='succeeded' and response.get('amount_received')==amount_cents:
        return 'approved'
    if response.get('status')=='canceled' and type(response.get('amount_received')) is int and response['amount_received']==0:
        return 'canceled'
    return 'review'


def verify_terminal_test_intent(response, *, intent_id, attempt_id, amount_cents):
    """Require card-present evidence as well as the original test attempt."""
    if (not isinstance(response,dict) or response.get('payment_method_types')!=['card_present']
            or response.get('capture_method')!='automatic'):
        return 'review'
    return verify_test_intent(response,intent_id=intent_id,attempt_id=attempt_id,amount_cents=amount_cents)
