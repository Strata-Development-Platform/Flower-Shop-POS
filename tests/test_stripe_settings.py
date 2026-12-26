import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import stripe_settings


class StripeSettingsTest(unittest.TestCase):
    def test_test_only_private_file_and_secret_validation(self):
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'stripe'
            keys={'publishable_key':'pk_test_12345678','secret_key':'sk_test_12345678'}
            stripe_settings.save(path,keys)
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            self.assertEqual(stripe_settings.read(path),keys)
            with self.assertRaises(ValueError):stripe_settings.save(path,{**keys,'secret_key':'sk_live_12345678'})
            self.assertEqual(stripe_settings.read(path),keys)
            path.chmod(0o644)
            with self.assertRaises(ValueError):stripe_settings.read(path)

    def test_test_key_cannot_change_after_a_stripe_attempt(self):
        from app import gateway_attempts
        db=sqlite3.connect(':memory:');self.addCleanup(db.close)
        gateway_attempts.initialize(db);db.commit()
        old={'publishable_key':'pk_test_12345678','secret_key':'sk_test_12345678'}
        gateway_attempts.prepare(db,checkout_key='test-checkout',provider='stripe',merchant='acct_12345678',
            environment='uat',amount_cents=1000,actor='1',context_hash='a'*64)
        stripe_settings.ensure_key_preserved(db,old,{**old,'publishable_key':'pk_test_87654321'})
        with self.assertRaises(ValueError):
            stripe_settings.ensure_key_preserved(db,old,{**old,'secret_key':'sk_test_87654321'})


class StripeRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_admin_same_origin_and_secret_redaction(self):
        from app import main
        from fastapi.responses import JSONResponse
        with TemporaryDirectory() as tmp:
            secret_path=Path(tmp)/'session'
            request=SimpleNamespace(url=SimpleNamespace(scheme='https'),base_url='https://pos.example/',
                headers={'origin':'https://pos.example'})
            keys={'publishable_key':'pk_test_12345678','secret_key':'sk_test_12345678'}
            with patch.object(main,'SECRET_FILE',secret_path),patch.object(main,'get_db',side_effect=lambda:sqlite3.connect(':memory:')), \
                 patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)), \
                 patch.object(main,'json_object',new=AsyncMock(return_value=keys)):
                denied=SimpleNamespace(url=SimpleNamespace(scheme='http'),base_url='http://pos.example/',headers={})
                self.assertEqual((await main.stripe_test_settings_save(denied)).status_code,403)
                saved=await main.stripe_test_settings_save(request)
                self.assertEqual(saved.status_code,200)
                result=await main.stripe_test_settings_get(request)
                data=json.loads(result.body)
                self.assertTrue(data['configured'])
                self.assertFalse(data['live_enabled'])
                self.assertNotIn('secret_key',data)
                self.assertNotIn(keys['secret_key'],result.body.decode())
                self.assertEqual(result.headers['cache-control'],'no-store')
                with patch.object(main.stripe_gateway,'StripeTestGateway') as gateway:
                    verified=await main.stripe_test_settings_connection(request)
                    self.assertEqual(verified.status_code,200)
                    self.assertFalse(json.loads(verified.body)['charged'])
                    gateway.return_value.test_connection.assert_called_once_with()
            with patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=JSONResponse({'error':'admin'},403))):
                self.assertEqual((await main.stripe_test_settings_get(request)).status_code,403)

    async def test_uat_creation_is_gated_and_uses_authoritative_preflight(self):
        from app import main,staff
        from contextlib import nullcontext
        request=SimpleNamespace(url=SimpleNamespace(scheme='https'),base_url='https://pos.example/',
            headers={'origin':'https://pos.example'})
        user=SimpleNamespace(id=5,allows=lambda permission:permission=='sell')
        marker=staff.CURRENT.set(user)
        self.addCleanup(staff.CURRENT.reset,marker)
        preflight={'ok':True,'charged':False,'saved':False,'checkout_key':'checkout-test-001','context_hash':'a'*64,'amount_cents':1000}
        row={'id':'a'*32,'status':'review','amount_cents':1000}
        result={'attempt':row,'client_secret':'pi_test_secret_synthetic'}
        with patch.object(main,'DEMO_MODE',False),patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)), \
             patch.object(main,'create_order_body',new=AsyncMock(return_value=preflight)) as validate, \
             patch.object(main,'json_object',new=AsyncMock(return_value={'items':[]})), \
             patch.object(main.stripe_settings,'lock',return_value=nullcontext()), \
             patch.object(main.stripe_settings,'read',return_value={'publishable_key':'pk_test_12345678','secret_key':'sk_test_12345678'}), \
             patch.object(main,'get_rw',side_effect=lambda:sqlite3.connect(':memory:')), \
             patch.object(main.stripe_test_attempts,'create',return_value=result) as create, \
             patch.object(main.stripe_gateway,'StripeTestGateway'):
            with patch.dict(main.os.environ,{'POS_STRIPE_UAT_SUBMIT':'0'}):
                self.assertEqual((await main.stripe_order_uat_create(request)).status_code,403)
                validate.assert_not_called();create.assert_not_called()
            with patch.dict(main.os.environ,{'POS_STRIPE_UAT_SUBMIT':'1'}):
                with patch.object(main,'json_object',new=AsyncMock(return_value={'payment':{'cvv':'123'}})):
                    self.assertEqual((await main.stripe_order_uat_create(request)).status_code,400)
                    validate.assert_not_called();create.assert_not_called()
                    self.assertEqual((await main.stripe_order_uat_preflight(request)).status_code,400)
                    validate.assert_not_called();create.assert_not_called()
                quote=await main.stripe_order_uat_preflight(request)
                self.assertEqual(json.loads(quote.body),{'amount_cents':1000,'order_saved':False})
                create.assert_not_called()
                validate.return_value={**preflight,'amount_cents':49}
                self.assertEqual((await main.stripe_order_uat_preflight(request)).status_code,400)
                create.assert_not_called()
                validate.return_value=preflight
                response=await main.stripe_order_uat_create(request)
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.headers['cache-control'],'no-store')
            self.assertFalse(json.loads(response.body)['order_saved'])
            self.assertEqual(create.call_args.kwargs['amount_cents'],1000)
            self.assertEqual(create.call_args.kwargs['actor'],'5')

    async def test_uat_attempt_list_is_scoped_and_contains_no_secrets(self):
        from app import main,staff,gateway_attempts
        request=SimpleNamespace(url=SimpleNamespace(scheme='https'))
        user=SimpleNamespace(id=5,allows=lambda permission:permission=='sell')
        marker=staff.CURRENT.set(user);self.addCleanup(staff.CURRENT.reset,marker)
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'test.db'
            with sqlite3.connect(path) as db:
                gateway_attempts.initialize(db);db.commit()
                for actor in ('5','6'):
                    gateway_attempts.prepare(db,checkout_key='synthetic-key-'+actor,provider='stripe',
                        merchant='acct_12345678',environment='uat',amount_cents=1000,actor=actor,context_hash='a'*64)
            def connect():
                db=sqlite3.connect(path);db.row_factory=sqlite3.Row;return db
            with patch.object(main,'DEMO_MODE',False),patch.object(main,'get_db',side_effect=connect), \
                 patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)), \
                 patch.dict(main.os.environ,{'POS_STRIPE_UAT_SUBMIT':'1'}):
                result=await main.stripe_uat_attempts(request)
            data=json.loads(result.body)
            self.assertEqual([row['checkout_key'] for row in data['attempts']],['synthetic-key-5'])
            self.assertNotIn('client_secret',result.body.decode())
            self.assertEqual(result.headers['cache-control'],'no-store')

    async def test_uat_page_requires_flag_https_and_admin(self):
        from app import main,staff
        from fastapi.responses import JSONResponse
        request=SimpleNamespace(url=SimpleNamespace(scheme='https'))
        marker=staff.CURRENT.set(SimpleNamespace(allows=lambda permission:permission=='sell'))
        self.addCleanup(staff.CURRENT.reset,marker)
        with patch.object(main,'DEMO_MODE',False),patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)):
            with patch.dict(main.os.environ,{'POS_STRIPE_UAT_SUBMIT':'0'}):
                self.assertEqual((await main.stripe_uat_page(request)).status_code,403)
            with patch.dict(main.os.environ,{'POS_STRIPE_UAT_SUBMIT':'1'}):
                result=await main.stripe_uat_page(request)
                self.assertEqual(result.status_code,200)
                self.assertEqual(result.headers['cache-control'],'private, no-store')
                self.assertIn('https://js.stripe.com',result.headers['content-security-policy'])
                self.assertNotIn('sk_test_',result.body.decode())
                self.assertEqual((await main.stripe_uat_page(SimpleNamespace(url=SimpleNamespace(scheme='http')))).status_code,403)
        with patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=JSONResponse({'error':'admin'},403))):
            self.assertEqual((await main.stripe_uat_page(request)).status_code,403)

    async def test_uat_cancel_requires_explicit_confirmation_and_sandbox_guard(self):
        from app import main,staff
        from contextlib import nullcontext
        request=SimpleNamespace(url=SimpleNamespace(scheme='https'),base_url='https://pos.example/',
            headers={'origin':'https://pos.example'})
        marker=staff.CURRENT.set(SimpleNamespace(id=5,allows=lambda permission:permission=='sell'))
        self.addCleanup(staff.CURRENT.reset,marker)
        row={'id':'a'*32,'status':'declined'}
        with patch.object(main,'DEMO_MODE',False),patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)), \
             patch.object(main.stripe_settings,'lock',return_value=nullcontext()), \
             patch.object(main.stripe_settings,'read',return_value={'secret_key':'sk_test_12345678'}), \
             patch.object(main,'get_rw',side_effect=lambda:sqlite3.connect(':memory:')), \
             patch.object(main.stripe_gateway,'StripeTestGateway'), \
             patch.object(main.stripe_test_attempts,'cancel',return_value=row) as cancel, \
             patch.dict(main.os.environ,{'POS_STRIPE_UAT_SUBMIT':'1'}):
            with patch.object(main,'json_object',new=AsyncMock(return_value={})):
                self.assertEqual((await main.stripe_uat_cancel(request,'a'*32)).status_code,400)
                cancel.assert_not_called()
            with patch.object(main,'json_object',new=AsyncMock(return_value={'confirmation':'CANCEL TEST'})):
                result=await main.stripe_uat_cancel(request,'a'*32)
            self.assertEqual(json.loads(result.body)['status'],'declined')
            self.assertEqual(cancel.call_args.args[-1],'5')


class ManagedQuoteTest(unittest.TestCase):
    def test_records_use_store_pricing_without_sending_record_identifiers(self):
        from unittest.mock import Mock
        from app import stripe_quotes
        pos=Mock()
        pos.SECRET=b'x'*32
        pos.financials.OrderLedger.return_value.entries={12:{'kind':'Invoice','included':True,'house':False,'due':8550}}
        pos.order_removal.pending.return_value=False
        pos.payment_requests.proposal.return_value=({}, {}, 'unchanged')
        pos.payment_requests.proposal_balance.return_value=(25000,True)
        pos.payment_requests.account.return_value=([],6100)
        pos.financials.cents.return_value=6700
        db=Mock()
        db.execute.return_value.fetchone.return_value=(json.dumps({'products':[
            {'sku':'fictional-flower','slug':'rose','price_cents':6300}]}),)
        with patch.object(stripe_quotes.storefront_orders,'checkout_location',return_value=1), \
             patch.object(stripe_quotes.storefront_payments,'published_cart',return_value=[]) as cart, \
             patch.object(stripe_quotes.storefront_payments,'price_checkout') as priced:
            for channel,source,cents in [('invoice','12',8550),('proposal','12',25000),('house','12',6100),
                                         ('website','fictional-flower',6700)]:
                result=stripe_quotes.record(pos,db,channel,source,1)
                self.assertEqual(set(result),{'channel','cents','quote'})
                self.assertEqual(result['cents'],cents)
                self.assertRegex(result['quote'],'^[a-f0-9]{64}$')
                self.assertEqual(result,stripe_quotes.record(pos,db,channel,source,1))
            self.assertEqual(cart.call_args.args[2]['items'][0]['unit_cents'],6300)
            self.assertEqual(priced.call_args.args[2]['order_type'],'Website / Pickup')
            pos.financials.OrderLedger.return_value.entries[12]['due']=0
            for channel,source in [('invoice','12'),('website','unknown'),('proposal','00'),('house','-1')]:
                with self.assertRaises(ValueError):
                    stripe_quotes.record(pos,db,channel,source,1)
