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
        self.exercise_pos(automatic=False)

    def test_standard_install_and_upgrade_keep_the_same_merchant(self):
        self.exercise_pos(automatic=True)

    def test_shared_host_configuration_and_supervisor_overrides(self):
        from app import stripe_onboarding as client
        defaults = self.root/'connect.json'
        self.enterContext(patch.object(client,'HOST_DEFAULTS',defaults))
        self.enterContext(patch.dict(os.environ,{'POS_STOREFRONT_ORIGIN':SHOP+'/'},clear=True))
        secret = secrets.token_bytes(32)
        def read():
            return client.managed_configuration(SHOP,secret)
        self.assertIsNone(read())
        defaults.write_text(json.dumps(dict(service=SERVICE, mode='test')))
        defaults.chmod(0o666)
        with self.assertRaises(ValueError):
            read()
        defaults.chmod(0o644)
        def owned_by_root(info):
            values = list(info)
            values[4] = 0
            return os.stat_result(values)
        file_stat, dir_stat = owned_by_root(defaults.stat()), owned_by_root(self.root.stat())
        with patch.object(os,'fstat',return_value=file_stat), patch.object(Path,'stat',return_value=dir_stat):
            settings = read()
        self.assertEqual(settings['service'], SERVICE)
        self.assertEqual(settings['origin'], SHOP)
        os.environ['POS_STRIPE_CONNECT_SERVICE'] = SERVICE
        self.assertEqual(read(),settings)
        os.environ['POS_STRIPE_CONNECT_MODE'] = 'live'
        self.assertNotEqual(read()['token'],settings['token'])
        os.environ['POS_STRIPE_CONNECT_ORIGIN'] = 'https://different.test'
        with self.assertRaises(ValueError):
            read()
        os.environ['POS_STRIPE_CONNECT_SERVICE'] = ''
        self.assertIsNone(read())

    def exercise_pos(self, automatic):
        from app import main, staff, stripe_onboarding
        from src.init_clean import initialize
        self.enterContext(patch.dict(os.environ, POS_STRIPE_CONNECT_SERVICE=SERVICE,
                                      POS_STOREFRONT_ORIGIN=SHOP, POS_STRIPE_CONNECT_MODE='test'))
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
            pos = TestClient(main.app,base_url=SHOP,follow_redirects=False)
            self.addCleanup(pos.close)
            identity = stripe_onboarding.IDENTITY_PATH
            if automatic:
                config = dict(self.config, shops={}, managed_origins=[SHOP])
                def restart():
                    self.service = TestClient(application(config,self.root/'auto.sqlite',self.provider),
                                              base_url=SERVICE,follow_redirects=False)
                    self.addCleanup(self.service.close)
                restart()
                self.token = stripe_onboarding.managed_configuration(SHOP, main.SECRET)['token']
                proof = pos.get(identity)
                self.assertEqual(proof.json(), {'token_sha256':digest(self.token)})
                self.assertEqual(proof.headers['cache-control'], 'no-store')
                self.assertEqual(pos.get('https://other.test'+identity).status_code,404)
                with patch.object(main,'DEMO_MODE',True):
                    self.assertNotEqual(pos.get(identity).status_code,200)
                with closing(main.get_rw()) as db, db:
                    db.execute("INSERT INTO meta(k,v) VALUES ('sample','1')")
                self.assertEqual(pos.get(identity).status_code,404)
                with closing(main.get_rw()) as db, db:
                    db.execute("DELETE FROM meta WHERE k='sample'")
                for standalone in (main.stripe_test_path(), main.stripe_test_readers_path()):
                    standalone.touch()
                    self.assertEqual(pos.get(identity).status_code,404)
                    standalone.unlink()
                transport = self.enterContext(patch('connect_service.service.HTTPSConnection'))
                response = transport.return_value.getresponse.return_value
                response.status, response.read.return_value = 200, proof.content
            else:
                file.write_text(json.dumps(dict(service=SERVICE,shop='one',origin=SHOP,mode='test',token=self.token)))
                file.chmod(0o600)
                self.assertEqual(pos.get(identity).status_code,404)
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
                if automatic:
                    restart()
                    self.assertFalse(file.exists())
                    with patch.object(main,'SECRET',secrets.token_bytes(32)):
                        self.assertEqual(pos.post(API,json={'action':'status'}).status_code,409)
                    transport.assert_called_once_with('florist.example.test', timeout=5)
                    transport.return_value.request.assert_called_once_with('GET', identity)
                self.assertEqual(pos.post(API,json={'action':'status'}).json()['stage'],'connected')
                self.assertEqual(pos.post(API,json={'action':'create'}).status_code,409)
            with closing(main.get_rw()) as db:
                for table in ('orders','payments','gateway_payment_attempts'):
                    self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],0)

    def test_proof_requires_approved_origin_correct_environment_and_private_token(self):
        from app.stripe_onboarding import managed_shop
        config = dict(self.config, shops={}, managed_origins=[SHOP])
        path = self.root/'auto.sqlite'
        with self.assertRaises(VerificationError):
            application(dict(self.config,managed_origins=[SHOP]), path, self.provider)
        for origin in ('http://shop.test','https://127.0.0.1','https://shop.test/path','https://shop.test@other.test'):
            with self.assertRaises(ValueError):
                application(dict(config,managed_origins=[origin]),path,self.provider)
        token = secrets.token_hex(32)
        with patch('connect_service.service.HTTPSConnection') as transport:
            for code, raw in ((302,b''),(200,b'A'*257),(200,json.dumps({'token_sha256':digest(token)}).encode())):
                response = transport.return_value.getresponse.return_value
                response.status, response.read.return_value = code, raw
                with TestClient(application(config,path,self.provider),base_url=SERVICE) as client:
                    def try_status(shop=managed_shop(SHOP), **changes):
                        return client.post('/v1/onboarding', headers={'X-Shop':shop,'Authorization':'Bearer '+digest(token)},
                            json={'action':'status','origin':SHOP,'mode':'test','proof':'a'*64,'receipt':None,**changes})
                    transport.reset_mock()
                    self.assertEqual(try_status(mode='live').status_code,409)
                    self.assertEqual(try_status(origin='https://other.test').status_code,409)
                    self.assertEqual(try_status(shop='unknown').status_code,409)
                    transport.assert_not_called()
                    self.assertEqual(try_status().status_code,409)
                    transport.assert_called_once()
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM managed_bindings').fetchone()[0],0)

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
