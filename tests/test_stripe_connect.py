"""Local fictional shop, real POS handlers and SQLite, isolated Stripe HTTP transport."""
import io
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs

from app import gateway_attempts, stripe_connect, stripe_gateway, stripe_settings

ORIGIN='https://localhost:8443'
PLATFORM='acct_Platform123'
SHOP='acct_Florist123'
CONFIG={'secret_key':'rk_test_12345678','publishable_key':'pk_test_12345678',
        'connect_origin':ORIGIN,'platform_account':PLATFORM,'connected_account':None,'setup_reference':None}


class LocalShop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app import main, staff
        self.main=main
        root=Path(self.enterContext(TemporaryDirectory()))
        self.db=root/'shop.sqlite'
        self.path=root/'stripe-test-config'
        stripe_settings.save(self.path,CONFIG)
        with closing(self.open_db()) as db:
            gateway_attempts.initialize(db)
            db.execute(main.gateway_reversals.SCHEMA)
            db.commit()
        self.request=SimpleNamespace(url=SimpleNamespace(scheme='https'),base_url=ORIGIN+'/',headers={'origin':ORIGIN})
        self.user=SimpleNamespace(id=1,admin=True,allows=lambda permission:permission=='sell')
        self.addCleanup(staff.CURRENT.reset,staff.CURRENT.set(self.user))
        self.enterContext(patch.dict(main.os.environ,{'POS_STRIPE_UAT_SUBMIT':'1'}))
        self.enterContext(patch.multiple(main,DEMO_MODE=False,SECRET_FILE=root/'session',get_db=self.open_db,
            get_rw=self.open_db,guard=AsyncMock(return_value=None),json_object=AsyncMock(),
            create_order_body=AsyncMock(return_value={'ok':True,'charged':False,'saved':False,
                'checkout_key':'fictional-checkout-001','context_hash':'a'*64,'amount_cents':1250})))
        opener=self.enterContext(patch.object(stripe_gateway,'build_opener'))
        opener.return_value.open.side_effect=self.stripe
        self.calls=[]
        self.ready=True
        self.account=SHOP
        self.lose_create=False
        self.link='https://accounts.stripe.com/r/test#one-use'
        self.live=False

    def open_db(self):
        return sqlite3.connect(self.db)

    def stripe(self,request,timeout):
        path=request.selector
        merchant=request.get_header('Stripe-account')
        self.calls.append((path,merchant))
        if path=='/v1/account':
            data={'object':'account','id':self.account if merchant else PLATFORM,'details_submitted':True,'type':'standard',
                  'charges_enabled':self.ready,'capabilities':{'card_payments':'active'},'payouts_enabled':False}
        elif path=='/v1/balance':
            data={'object':'balance','livemode':self.live}
        elif path=='/v2/core/accounts':
            self.assertIsNone(merchant)
            body=json.loads(request.data)
            self.assertEqual(body['dashboard'],'full')
            self.assertEqual(set(body['configuration']),{'merchant'})
            self.assertEqual(body['defaults']['responsibilities'],{'fees_collector':'stripe','losses_collector':'stripe'})
            ref=stripe_settings.read(self.path)['setup_reference']
            self.assertEqual(request.get_header('Idempotency-key'),'pos_florist_'+ref)
            if self.lose_create:
                raise TimeoutError
            data={'object':'v2.core.account','id':SHOP,'livemode':False,'dashboard':'full','metadata':body['metadata']}
        elif path=='/v2/core/account_links':
            self.assertIsNone(merchant)
            body=json.loads(request.data)
            self.assertEqual(body['account'],SHOP)
            self.assertEqual(body['use_case']['account_onboarding']['return_url'],ORIGIN+'/stripe-uat/return')
            data={'object':'v2.core.account_link','account':SHOP,'livemode':False,'url':self.link}
        elif path=='/v1/payment_intents':
            self.assertEqual(merchant,SHOP)
            form=parse_qs(request.data.decode())
            self.assertNotIn('application_fee_amount',form)
            self.assertFalse(any(key.startswith('transfer_data') for key in form))
            self.attempt=form['metadata[pos_attempt]'][0]
            self.assertEqual(request.get_header('Idempotency-key'),'pos_test_'+self.attempt)
            self.intent={'object':'payment_intent','id':'pi_Fictional123','amount':int(form['amount'][0]),
                         'currency':'usd','metadata':{'pos_attempt':self.attempt},'livemode':False}
            data={**self.intent,'client_secret':'pi_Fictional123_secret_fake12345','status':'requires_payment_method'}
        elif path=='/v1/payment_intents/pi_Fictional123?expand%5B%5D=latest_charge':
            self.assertEqual(merchant,SHOP)
            data={**self.intent,'status':'succeeded','amount_received':self.intent['amount']}
        else:
            self.fail('Unexpected Stripe request '+path)
        return io.BytesIO(json.dumps(data).encode())

    async def setup_action(self,action,**extra):
        self.main.json_object.return_value={'action':action,**extra}
        return await self.main.stripe_connect_setup(self.request)

    async def test_setup_and_direct_card_reconciliation(self):
        result=await self.setup_action('create')
        self.assertEqual(json.loads(result.body),{'url':self.link})
        self.assertEqual(result.headers['cache-control'],'no-store')
        self.assertEqual((await self.setup_action('create')).status_code,409)
        self.assertEqual((await self.setup_action('resume')).status_code,200)
        self.assertEqual(self.calls.count(('/v2/core/accounts',None)),1)
        settings=await self.main.stripe_test_settings_get(self.request)
        self.assertEqual(json.loads(settings.body)['connected_account'],SHOP)
        for value in (PLATFORM,CONFIG['secret_key'],CONFIG['publishable_key'],self.link):
            self.assertNotIn(value,settings.body.decode())
        self.assertNotIn(self.link,self.path.read_text())
        self.assertEqual(json.loads((await self.setup_action('status')).body),
                         {'account':SHOP,'cards':True,'submitted':True,'payouts':False})
        self.main.json_object.return_value={'items':[],'payment_method':'credit_card',
                                            'payment':{'method':'credit_card','amount':'12.50'}}
        created=await self.main.stripe_order_uat_create(self.request)
        self.assertEqual(created.status_code,200)
        result=json.loads(created.body)
        self.assertEqual(result['connected_account'],SHOP)
        self.assertFalse(result['order_saved'])
        self.assertEqual(result['amount_cents'],1250)
        self.assertNotIn(CONFIG['secret_key'],created.body.decode())
        repeat=await self.main.stripe_order_uat_create(self.request)
        self.assertIsNone(json.loads(repeat.body)['client_secret'])
        self.assertEqual(self.calls.count(('/v1/payment_intents',SHOP)),1)
        verified=await self.main.stripe_uat_reconcile(self.request,self.attempt)
        self.assertEqual(json.loads(verified.body)['status'],'approved')
        with closing(self.open_db()) as db:
            row=gateway_attempts.get(db,self.attempt)
            self.assertEqual(row['merchant'],SHOP)
            self.assertIsNone(row['ledger_key'])
            self.assertNotIn('secret_',str(row))

    async def test_account_and_readiness_fail_closed(self):
        self.main.json_object.return_value={'items':[],'payment_method':'credit_card',
                                            'payment':{'method':'credit_card','amount':'12.50'}}
        self.assertEqual((await self.main.stripe_order_uat_create(self.request)).status_code,409)
        self.assertFalse(self.calls)
        stripe_settings.save(self.path,{**CONFIG,'connected_account':SHOP})
        for self.account,self.ready in [(PLATFORM,True),('acct_AnotherShop',True),(SHOP,False)]:
            self.assertEqual((await self.main.stripe_order_uat_preflight(self.request)).status_code,409)
            self.assertEqual((await self.main.stripe_order_uat_create(self.request)).status_code,409)
        self.assertFalse(any('payment_intents' in path for path,_ in self.calls))
        with closing(self.open_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM gateway_payment_attempts').fetchone()[0],0)

    async def test_interrupted_creation_never_sent_twice(self):
        self.lose_create=True
        for _ in range(2):
            self.assertEqual((await self.setup_action('create')).status_code,409)
        self.assertEqual(self.calls.count(('/v2/core/accounts',None)),1)
        settings=json.loads((await self.main.stripe_test_settings_get(self.request)).body)
        self.assertTrue(settings['setup_pending'])
        self.assertFalse(settings['configured'])

    async def test_reject_live_mode_and_foreign_onboarding_links(self):
        self.live=True
        self.assertEqual((await self.setup_action('create')).status_code,409)
        self.assertNotIn(('/v2/core/accounts',None),self.calls)
        self.live=False
        self.link='https://accounts.stripe.com.example.org/link'
        self.assertEqual((await self.setup_action('create')).status_code,409)
        self.assertEqual(stripe_settings.read(self.path)['connected_account'],SHOP)

    async def test_browser_cannot_change_binding_or_select_another_florist(self):
        self.assertEqual((await self.setup_action('create',account=SHOP)).status_code,400)
        self.main.json_object.return_value={k:CONFIG[k] for k in ('secret_key','publishable_key')}
        self.assertEqual((await self.main.stripe_test_settings_save(self.request)).status_code,400)
        self.user.admin=False
        self.assertEqual((await self.setup_action('create')).status_code,403)
        self.user.admin=True
        self.request.headers['origin']='https://other.invalid'
        self.assertEqual((await self.setup_action('create')).status_code,403)
        self.request.base_url='https://other.invalid/'
        self.assertEqual((await self.setup_action('create')).status_code,409)
        self.assertFalse(self.calls)

    def test_trusted_provision_checks_both_accounts_and_never_replaces_secrets(self):
        other=self.path.with_name('fresh-config')
        bound={**CONFIG,'connected_account':SHOP}
        with self.assertRaises(ValueError):stripe_connect.provision(other,{**bound,'platform_account':'acct_AnotherPlatform'})
        self.assertFalse(other.exists())
        self.account=PLATFORM
        with self.assertRaises(stripe_gateway.StripeUncertain):stripe_connect.provision(other,bound)
        self.assertFalse(other.exists())
        self.account=SHOP
        stripe_connect.provision(other,bound)
        self.assertEqual(other.stat().st_mode & 0o777,0o600)
        with self.assertRaises(ValueError):stripe_connect.provision(other,CONFIG)
        self.assertEqual(stripe_settings.read(other),bound)
        self.assertFalse(any(path.startswith('/v2') for path,_ in self.calls))

    async def test_attempt_history_blocks_a_new_merchant(self):
        with closing(self.open_db()) as db:
            gateway_attempts.prepare(db,checkout_key='existing',provider='stripe',merchant=SHOP,
                environment='uat',amount_cents=1000,actor='1',context_hash='a'*64)
        self.assertEqual((await self.setup_action('create')).status_code,409)
        self.assertFalse(self.calls)

    def test_config_boundaries(self):
        with self.assertRaises(ValueError):stripe_settings.validate(CONFIG)
        for change in [{'connected_account':PLATFORM},{'connected_account':''},{'secret_key':'sk_test_12345678'},
                       {'secret_key':'rk_live_12345678'},{'connect_origin':'https://shop.example'}]:
            with self.assertRaises(ValueError):stripe_settings.save(self.path,{**CONFIG,**change})
        with self.assertRaises(ValueError):stripe_connect.gateway(CONFIG,ORIGIN)
        self.assertEqual(stripe_settings.read(self.path),CONFIG)
