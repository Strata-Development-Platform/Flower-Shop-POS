"""Run POS, service, SQLite and the Stripe SDK locally. No external requests."""
import io
import json
import os
import secrets
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import stripe
from fastapi.testclient import TestClient

from .provider import Provider, VerificationError
from .service import application, digest, create_app


SERVICE = 'https://connect.example.test'
SHOP = 'https://florist.example.test'
ACCOUNT = 'acct_Florist123'
PLATFORM = 'acct_Platform123'
API = '/api/settings/stripe/onboarding'


class Transport(stripe.HTTPClient):
    name = 'fixture'
    merchant = ACCOUNT
    live = False
    lost = False
    active = True
    scope = 'read_write'

    def __init__(self):
        super().__init__()
        self.requests = []

    def request(self, method, url, headers, post_data=None, **kwargs):
        path = urlsplit(url).path
        self.requests.append(path)
        if path == '/v1/account':
            data = {'object':'account','id':PLATFORM}
        elif path == '/v1/balance':
            data = {'object':'balance','livemode':False}
        elif path == '/oauth/token':
            assert url == 'https://connect.stripe.com/oauth/token'
            assert parse_qs(post_data)['code'] == ['authcode']
            data = {'stripe_user_id':self.merchant,'scope':self.scope,'livemode':self.live,
                    'token_type':'bearer','access_token':'transient','refresh_token':'discard'}
        elif path == '/v1/accounts/' + ACCOUNT:
            data = {'object':'account','id':self.merchant,'controller':{'stripe_dashboard':{'type':'full'}},
                    'details_submitted':True,'charges_enabled':self.active,'payouts_enabled':False,
                    'capabilities':{'card_payments':'active'},'email':'private@example.test'}
        elif path == '/v2/core/accounts':
            body = json.loads(post_data)
            assert body['dashboard']=='full' and set(body['configuration'])=={'merchant'}
            assert set(body['defaults']['responsibilities'].values())=={'stripe'}
            assert headers['Idempotency-Key']=='florist_'+body['metadata']['pos_setup']
            if self.lost:
                raise TimeoutError()
            data = {'id':ACCOUNT,'object':'v2.core.account','dashboard':'full',
                    'metadata':body['metadata'],'livemode':self.live}
        elif path == '/v2/core/account_links':
            body = json.loads(post_data)
            assert body['use_case']['account_onboarding']['return_url']==SHOP+'/stripe-connect-return'
            data = {'object':'v2.core.account_link','account':body['account'],'livemode':self.live,
                    'url':'https://accounts.stripe.com/r/test#temporary'}
        else:
            raise AssertionError(path)
        return json.dumps(data), 200, {'Content-Type':'application/json','Request-Id':'req_fixture'}


class ConnectTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.token = secrets.token_urlsafe(32)
        self.other = secrets.token_urlsafe(32)
        self.config = {'service':SERVICE,'mode':'test','platform':PLATFORM,'client_id':'ca_12345678',
                       'key':'rk_test_12345678','shops':{
                           'one':{'origin':SHOP,'token_sha256':digest(self.token)},
                           'two':{'origin':'https://other.test','token_sha256':digest(self.other)}}}
        self.http = Transport()
        self.provider = Provider(self.config,http=self.http)
        self.path = self.root/'registry.sqlite'
        self.service = TestClient(application(self.config,self.path,self.provider),
                                  base_url=SERVICE,follow_redirects=False)
        self.addCleanup(self.service.close)

    def call(self, action, shop='one', token=None, **changes):
        body = {'action':action,'mode':'test','origin':self.config['shops'][shop]['origin'],
                'proof':'a'*64,'receipt':None,**changes}
        return self.service.post('/v1/onboarding',json=body,
             headers={'Authorization':'Bearer '+(token or self.token),'X-Shop':shop})

    def authorize(self, **kwargs):
        result = self.call('authorize',**kwargs)
        self.assertEqual(result.status_code,200)
        url = urlsplit(result.json()['url'])
        self.assertEqual(url.netloc,'connect.stripe.com')
        params = parse_qs(url.query)
        self.assertEqual(params['redirect_uri'],[SERVICE+'/oauth/callback'])
        self.assertEqual(params['scope'],['read_write'])
        return params['state'][0]

    def callback(self, state, **kwargs):
        return self.service.get('/oauth/callback',params={'state':state, **(kwargs or {'code':'authcode'})})

    def test_existing_session_single_use_and_unique_merchant(self):
        state = self.authorize()
        self.assertEqual(self.call('create').status_code,409)
        self.assertEqual(self.callback('a'*43).status_code,409)
        response = self.callback(state)
        self.assertEqual(response.status_code,303)
        self.assertEqual(response.headers['referrer-policy'],'no-referrer')
        dest,receipt = response.headers['location'].split('#')
        self.assertEqual(dest,SHOP+'/stripe-connect-return')
        self.assertEqual(self.callback(state).status_code,409)
        self.assertEqual(self.http.requests.count('/oauth/token'),1)
        self.assertEqual(self.call('finish',receipt=receipt,proof='b'*64).status_code,409)
        result = self.call('finish',receipt=receipt)
        self.assertEqual(result.json(),{'account':ACCOUNT,'mode':'test','stage':'connected',
            'submitted':True,'cards':True,'payouts':False,'created':False})
        self.assertEqual(self.call('finish',receipt=receipt).status_code,409)
        self.assertEqual(self.call('create').status_code,409)
        self.assertEqual(self.callback(self.authorize(shop='two',token=self.other)).status_code,409)
        self.assertNotIn('/v2/core/accounts',self.http.requests)
        for secret in [receipt,state,'authcode','transient','private@example.test',self.token]:
            self.assertNotIn(secret.encode(),self.path.read_bytes())

    def test_cancelled_and_expired_state_do_not_exchange(self):
        result = self.callback(self.authorize(),error='access_denied')
        self.assertTrue(result.headers['location'].endswith('?cancelled=1'))
        self.assertEqual(self.call('status').json()['stage'],'available')
        state = self.authorize()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE shops SET expires=0')
        self.assertEqual(self.callback(state).status_code,409)
        self.assertNotIn('/oauth/token',self.http.requests)

    def test_no_substitution_or_environment_mix(self):
        for change in [{'mode':'live'},{'origin':SERVICE},{'token':self.other},
                       {'account':ACCOUNT},{'shop':'two'}]:
            self.assertEqual(self.call('create',**change).status_code,409)
        self.http.live = True
        self.assertEqual(self.callback(self.authorize()).status_code,409)
        self.http.live = False
        self.http.scope = 'read_only'
        self.assertEqual(self.callback(self.authorize()).status_code,409)
        self.http.scope = 'read_write'
        self.http.merchant = PLATFORM
        self.assertEqual(self.callback(self.authorize()).status_code,409)
        self.assertNotIn('/v2/core/accounts',self.http.requests)

    def test_new_merchant_resumes_and_rechecks(self):
        self.assertEqual(self.call('create').status_code,200)
        self.assertEqual(self.call('create').status_code,409)
        self.assertEqual(self.call('resume').status_code,200)
        self.assertEqual(self.http.requests.count('/v2/core/accounts'),1)
        self.http.active = False
        self.assertFalse(self.call('status').json()['cards'])
        self.http.merchant = PLATFORM
        self.assertEqual(self.call('status').json()['stage'],'unverified')
        self.assertNotIn(b'temporary',self.path.read_bytes())

    def test_ambiguous_creation_blocks_duplicate(self):
        self.http.lost = True
        self.assertEqual(self.call('create').status_code,409)
        self.assertEqual(self.call('status').json()['stage'],'review')
        self.assertEqual(self.call('create').status_code,409)
        self.assertEqual(self.call('authorize').status_code,409)
        self.assertEqual(self.http.requests.count('/v2/core/accounts'),1)

    def test_live_requires_operator_opt_in_and_matching_keys(self):
        path=self.root/'operator'
        path.write_text(json.dumps({**self.config,'mode':'live'}))
        path.chmod(0o600)
        with patch.dict(os.environ,{'STRATA_CONNECT_CONFIG':str(path),'STRATA_CONNECT_DATA':str(self.root),
                                    'STRATA_CONNECT_ALLOW_LIVE':'0'}):
            with self.assertRaises(VerificationError):create_app()
            os.environ['STRATA_CONNECT_ALLOW_LIVE']='1'
            with self.assertRaises(VerificationError):create_app()

    def test_real_pos_routes_through_service_and_sdk(self):
        from app import main, staff, stripe_onboarding
        from src.init_clean import initialize
        path = initialize(self.root/'shop.sqlite')
        with patch.multiple(main, DB=str(path), SECRET_FILE=self.root/'session',
                            INITIAL_PASSWORD_FILE=self.root/'initial', DEMO_MODE=False, LIVE_DEMO=False):
            main.initialize_locations(path)
            with closing(main.get_rw()) as db, db:
                db.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES ('access_mode','https','Network access','text')")
                db.execute("UPDATE staff_accounts SET must_change_password=0 WHERE company_role='owner'")
                owner = db.execute("SELECT id FROM staff_accounts WHERE company_role='owner'").fetchone()[0]
                session = staff.new_session(db,owner,120)
                second = staff.new_session(db,owner,120)
            file = self.root/'stripe-onboarding'
            file.write_text(json.dumps(dict(service=SERVICE,shop='one',origin=SHOP,mode='test',token=self.token)))
            file.chmod(0o600)
            pos = TestClient(main.app,base_url=SHOP,follow_redirects=False)
            self.addCleanup(pos.close)
            pos.headers['origin']=SHOP
            self.assertNotEqual(pos.post(API,json={'action':'authorize'}).status_code,200)
            pos.cookies.set(main.COOKIE,session)
            settings = pos.get('/api/settings/stripe/test')
            self.assertEqual(settings.json()['onboarding_mode'],'test')
            self.assertNotIn(self.token,settings.text)
            self.assertEqual(pos.post(API,headers={'origin':SERVICE},json={'action':'create'}).status_code,403)
            self.assertEqual(pos.post(API,json={'action':'create','account':ACCOUNT}).status_code,400)
            self.assertEqual(pos.put('/api/settings/stripe/test',json={}).status_code,403)

            def relay(request,timeout):
                self.assertEqual(request.full_url,SERVICE+'/v1/onboarding')
                response = self.service.post('/v1/onboarding',headers=dict(request.header_items()),content=request.data)
                if not response.is_success:
                    raise HTTPError(request.full_url,response.status_code,'test',{},None)
                return io.BytesIO(response.content)

            with patch.object(stripe_onboarding,'build_opener') as opener:
                opener.return_value.open.side_effect=relay
                result = pos.post(API,json={'action':'authorize'})
                self.assertEqual(result.status_code,200)
                state = parse_qs(urlsplit(result.json()['url']).query)['state'][0]
                redirect = self.callback(state)
                page = pos.get('/stripe-connect-return')
                self.assertEqual(page.status_code,200)
                self.assertIn('stripe-return.js',page.text)
                data = {'action':'finish','receipt':urlsplit(redirect.headers['location']).fragment}
                pos.cookies.set(main.COOKIE,second)
                self.assertEqual(pos.post(API,json=data).status_code,409)
                pos.cookies.set(main.COOKIE,session)
                result=pos.post(API,json=data)
                self.assertEqual(result.json()['account'],ACCOUNT)
                self.assertNotIn('transient',result.text)
                self.assertEqual(pos.post(API,json={'action':'status'}).json()['stage'],'connected')
                self.assertEqual(pos.post(API,json={'action':'create'}).status_code,409)
            with closing(main.get_rw()) as db:
                for table in ('orders','payments','gateway_payment_attempts'):
                    self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)

    def test_operator_registration_never_overwrites_or_copies_platform_keys(self):
        from .register import prepare
        folder=self.root/'new'
        prepare(folder,'three',SHOP,SERVICE,'test')
        data=json.loads((folder/'stripe-onboarding').read_text())
        public=json.loads((folder/'registry-entry.json').read_text())
        self.assertEqual(set(data),{'shop','origin','mode','service','token'})
        self.assertEqual(public['three']['token_sha256'],digest(data['token']))
        self.assertEqual((folder/'stripe-onboarding').stat().st_mode & 0o777,0o600)
        with self.assertRaises(FileExistsError):prepare(folder,'three',SHOP,SERVICE,'test')
