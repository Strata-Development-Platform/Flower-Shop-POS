"""Retail checkout must share the authoritative order and account balances."""
from decimal import Decimal
from uuid import uuid4
import unittest
import test_locations as fixtures


class RegisterFixture:
    setUp = fixtures.LocationTest.setUp
    client = fixtures.LocationTest.client
    sign_in_temporary = fixtures.LocationTest.sign_in_temporary
    change_temporary_password = fixtures.LocationTest.change_temporary_password
    post = fixtures.LocationTest.post
    get = fixtures.LocationTest.get
    add_staff = fixtures.LocationTest.add_staff

    def setup_register(self, client=None):
        self.post(client or self.owner, '/api/staff/register', {'register_id':1})

    def cart(self, **changes):
        return {'items':[{'name':'Counter flowers','qty':'2','price':'10','discount':'0'}],
                'fulfillment':'pickup','delivery_date':'2026-11-21','pickup_time':'00:00',
                'sender':{},'recipient':{},'delivery_charge':'999',**changes}

    def payload(self, cart=None, method='cash', client=None, **changes):
        client=client or self.owner
        cart=cart or self.cart()
        quote=self.post(client,'/api/register/quote',cart)
        total=quote['credit_total'] if method=='credit_card' else quote['base_total']
        return {**cart,'method':method,'payment_amount':quote['base_total'],'cash_given':quote['base_total'],
                'expected_total':total,'expected_payment_total':'0' if method=='house_account' else total,
                'request_key':uuid4().hex,'card_confirmed':method=='credit_card',**changes}


class RetailRegisterTest(RegisterFixture, unittest.TestCase):
    def test_selected_clover_gateway_requires_a_terminal_and_honors_switch_away(self):
        from unittest.mock import patch
        self.setup_register()
        self.post(self.owner, '/api/settings', {'payment_settings_provider':'clover'})
        body = self.payload(method='credit_card')
        clover = self.main.clover_cloud
        with patch.object(clover, 'terminal', return_value=None):
            context = self.get(self.owner, '/api/register/context')
            self.assertTrue(context['clover_required'])
            self.assertFalse(context['clover_terminal'])
            self.post(self.owner, '/api/register/checkout', body, 409)
        config = clover.Terminal('sandbox','shop','serial','/test-token','','')
        with patch.object(clover, 'terminal', return_value=config), patch.object(clover, 'exchange') as exchange:
            self.assertTrue(self.get(self.owner, '/api/register/context')['clover_terminal'])
            self.post(self.owner, '/api/settings', {'payment_settings_provider':'external'})
            self.assertFalse(self.get(self.owner, '/api/register/context')['clover_terminal'])
            response = self.owner.post('/api/register/clover/sale',json=body,
                                       headers={'origin':str(self.owner.base_url).rstrip('/')})
            self.assertEqual(response.status_code,409)
            exchange.assert_not_called()

    def test_clover_approval_recovery_and_inventory(self):
        from unittest.mock import patch
        clover = self.main.clover_cloud
        self.setup_register()
        with self.main.get_rw() as db, db:
            db.execute("INSERT INTO catalog(sku,name,price,stock_status,stock_quantity) VALUES('ROSE','Rose',10,'in-stock',1)")
        cart = self.cart(items=[{'sku':'ROSE','name':'Rose','qty':1,'price':10}])
        body = self.payload(cart, method='credit_card', card_confirmed=False)
        config = clover.Terminal('sandbox','shop','serial','/test-token','','')
        path = '/api/register/clover/sale'
        origin = {'origin':str(self.owner.base_url).rstrip('/')}
        with patch.object(clover,'terminal',return_value=config), patch.object(clover,'exchange',
                side_effect=[TimeoutError(),('approved','ABCD123456789','0014','Visa')]) as exchange:
            self.assertEqual(self.owner.post(path,json=body,headers=origin).status_code,503)
            self.assertEqual(self.get(self.owner,'/api/register/context')['clover_pending']['request_key'],body['request_key'])
            sale = self.owner.post(path,json=body,headers=origin)
            self.assertEqual(sale.status_code,200,sale.text)
            replay = self.owner.post(path,json=body,headers=origin)
            self.assertEqual(replay.json(),sale.json())
            self.assertEqual([call.args[2] for call in exchange.call_args_list],[True,False])
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?",(sale.json()['entity_id'],)).fetchone()[0],1)
            self.assertEqual(db.execute("SELECT state FROM clover_sales").fetchone()[0],'posted')
        printed = self.owner.get(f"/print/{sale.json()['entity_id']}/receipt")
        self.assertIn("Card ending 0014", printed.text)
        card = self.get(self.owner, f"/api/order/{sale.json()['entity_id']}/audit")["audit"][0]["card"]
        self.assertEqual(card, {"type": "Visa", "number": "xxxx-xxxx-xxxx-0014", "expiration": None, "source": "POS"})

    def test_paired_usb_connector_register_sale(self):
        from unittest.mock import patch
        self.setup_register()
        body = self.payload(method='credit_card',card_confirmed=False)
        profile = self.post(self.owner,'/api/settings/terminal-printers',{'name':'USB desk'})['terminal_id']
        root = '/api/terminal-print'
        path = root+'/register/clover/sale'
        code = self.post(self.owner,root+'/setup/'+profile,{'action':'pair'})['code']
        agent = self.client()
        token = agent.post(root+'/device/pair',json={'code':code}).json()['token']
        auth = {'Authorization':'Bearer '+token}
        origin = {'Origin':str(self.owner.base_url).rstrip('/')}
        config = self.main.clover_cloud.Terminal('sandbox','shop','serial','','usb:'+profile,'',profile,'remote.app')
        with patch.object(self.main.clover_cloud,'terminal',return_value=config):
            waiting = self.owner.post(path,json=body,headers=origin)
            self.assertEqual(waiting.status_code,202,waiting.text)
            remove_path = root+'/setup/'+profile
            self.post(self.owner,remove_path,{'action':'remove'},409)
            poll = agent.post(root+'/device/poll',json={'printers':[],'clover_usb':True},headers=auth)
            self.assertEqual(poll.status_code,200,poll.text)
            job = poll.json()['clover']
            self.assertEqual((job['action'],job['serial']),('sale','serial'))
            result = dict(type='clover_usb',id=job['id'],state='approved',payment='ABCD123456789',amount=job['amount'])
            self.assertEqual(agent.post(root+'/device/result',json=result,headers=auth).status_code,200)
            self.post(self.owner,remove_path,{'action':'remove'},409)
            sale = self.owner.post(path,json=body,headers=origin)
            self.assertEqual(sale.status_code,200,sale.text)
            self.assertEqual(self.owner.post(path,json=body,headers=origin).json(),sale.json())
            self.post(self.owner,remove_path,{'action':'remove'})
            profiles = self.get(self.owner,'/api/settings/terminal-printers')
            self.assertNotIn(profile,[row['terminal_id'] for row in profiles])
            self.assertEqual(agent.post(root+'/device/poll',json={'printers':[]},headers=auth).status_code,401)
            self.assertEqual(self.get(self.owner,root+'/status')['mode'],'standard')

    def test_counted_stock_deducts_once_and_rejects_overselling(self):
        self.setup_register()
        with self.main.get_rw() as db, db:
            db.execute("INSERT INTO catalog(sku,name,price,stock_status,stock_quantity) VALUES('ROSE','Roses',10,'in-stock',3)")
        cart=self.cart(items=[{'sku':'ROSE','name':'Roses','qty':'2','price':'10','discount':'0'}])
        body=self.payload(cart)
        saved=self.post(self.owner,'/api/register/checkout',body)
        self.assertEqual(self.post(self.owner,'/api/register/checkout',body),saved)
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0],1)
        self.post(self.owner,'/api/register/checkout',{**body,'request_key':uuid4().hex},409)
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0],1)

    def test_integrated_card_sale_holds_and_posts_counted_stock_once(self):
        from contextlib import nullcontext
        from unittest.mock import Mock, patch
        self.setup_register()
        with self.main.get_rw() as db, db:
            db.execute("INSERT INTO catalog(sku,name,price,stock_status,stock_quantity) VALUES('ROSE','Roses',10,'in-stock',3)")
        cart=self.cart(items=[{'sku':'ROSE','name':'Roses','qty':'2','price':'10','discount':'0'}])
        body=self.payload(cart,method='credit_card')
        gateway=Mock(merchant_id='123',base='https://example.cardconnect.com/cardconnect/rest/')
        gateway.authorize.side_effect=lambda **kwargs:{'merchid':'123','retref':'123456789012'}
        gateway.inquire.side_effect=lambda ref:{'merchid':'123','retref':ref,'respstat':'A',
            'orderid':gateway.authorize.call_args.kwargs['order_id'],
            'amount':f"{gateway.authorize.call_args.kwargs['cents']/100:.2f}",'setlstat':'Queued for Capture'}
        with patch.object(self.main,'production_payment_guard',return_value=None), \
             patch.object(self.main,'cardpointe_production_enabled',return_value=True), \
             patch.object(self.main,'production_gateway',return_value=gateway), \
             patch.object(self.main.cardpointe_settings,'lock',return_value=nullcontext()):
            payload={'checkout':body,'token':'9000000000000000','expiry':'1230'}
            result=self.owner.post('/api/register/cardpointe/production/submit',json=payload)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.owner.post('/api/register/cardpointe/production/submit',json=payload).status_code,200)
            insufficient={**body,'request_key':uuid4().hex}
            rejected=self.owner.post('/api/register/cardpointe/production/submit',json={**payload,'checkout':insufficient})
            self.assertEqual(rejected.status_code,409,rejected.text)
        gateway.authorize.assert_called_once()
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ('card:'+body['request_key'],)).fetchone()[0], 'consumed')

    def test_guest_cash_sale_change_and_idempotency_preserve_totals(self):
        self.setup_register()
        body=self.payload(cash_given='30')
        saved=self.post(self.owner,'/api/register/checkout',body)
        self.assertEqual(Decimal(saved['change']),Decimal('8.60'))
        self.assertEqual(saved['grand_total'],21.4)
        detail=self.get(self.owner,f"/api/order/{saved['entity_id']}")
        self.assertEqual(detail['detail_status'],'Taken/Delivered')
        self.assertFalse(detail['customer_id'])
        self.assertEqual(detail['delivery_charge'],0)
        self.post(self.owner,'/api/settings',{'tax_rate':'10'})
        self.assertEqual(self.post(self.owner,'/api/register/checkout',body),saved)
        with self.main.get_db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM payments WHERE entity_id=?',(saved['entity_id'],)).fetchone()[0],1)
        self.assertEqual(self.owner.get(saved['receipt_url']).status_code,200)

    def test_saved_sale_replays_when_its_custom_tender_is_disabled(self):
        self.setup_register()
        payment_types = self.post(self.owner, '/api/settings/payment-types', {'name': 'Shop Voucher'})
        method = next(row['code'] for row in payment_types['rows'] if row['name'] == 'Shop Voucher')
        body = self.payload(method=method)
        path = '/api/register/checkout'
        saved = self.post(self.owner, path, body)
        self.assertEqual(self.owner.put(f'/api/settings/payment-types/{method}', json={'active': False}).status_code, 200)
        self.assertEqual(self.post(self.owner, path, body), saved)
        self.post(self.owner, path, {**body, 'expected_total': '22.00'}, 409)
        self.post(self.owner, path, {**body, 'request_key': uuid4().hex}, 400)
        with self.main.get_db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM payments WHERE entity_id=?',
                                        (saved['entity_id'],)).fetchone()[0], 1)

    def test_card_fee_waiver_requotes_and_resets(self):
        self.setup_register()
        self.post(self.owner, '/api/settings', {'credit_card_fee_enabled':'1','credit_card_fee_rate':'3'})
        cart = self.cart(waive_credit_card_fee=True)
        body = self.payload(cart, 'credit_card')
        self.assertEqual(body['expected_total'], '21.40')
        self.post(self.owner, '/api/register/checkout', {**body, 'waive_credit_card_fee':False}, 409)
        saved = self.post(self.owner, '/api/register/checkout', body)
        self.assertEqual(saved['grand_total'], 21.4)
        self.assertGreater(Decimal(self.payload(method='credit_card')['expected_total']), Decimal('21.40'))

    def test_card_fee_and_tax_match_saved_payment_and_check_reference(self):
        self.setup_register()
        self.post(self.owner,'/api/settings',{'credit_card_fee_enabled':'1','credit_card_fee_rate':'3'})
        cart=self.cart(items=[{'name':'Arrangement','qty':'2','price':'10','discount':'2'}])
        quote=self.post(self.owner,'/api/register/quote',cart)
        self.assertEqual(quote['line_totals']['1'],'18.00')
        self.assertEqual(quote['base_total'],'19.26')
        body=self.payload(cart,'credit_card')
        self.post(self.owner,'/api/register/checkout',{**body,'card_confirmed':False},400)
        saved=self.post(self.owner,'/api/register/checkout',body)
        self.assertEqual(Decimal(str(saved['grand_total'])),Decimal(quote['credit_total']))
        check=self.post(self.owner,'/api/register/checkout',self.payload(method='check',check_number='00129'))
        with self.main.get_db() as db:
            payment=db.execute('SELECT * FROM payments WHERE entity_id=?',(check['entity_id'],)).fetchone()
            self.assertEqual(payment['check_number'],'00129')

    def test_underpayment_missing_price_stale_quote_and_permissions(self):
        self.setup_register()
        self.post(self.owner,'/api/register/checkout',self.payload(cash_given='1'),400)
        self.post(self.owner,'/api/register/checkout',self.payload(payment_amount='1',expected_payment_total='1'),400)
        self.post(self.owner,'/api/register/quote',self.cart(items=[{'name':'Unpriced','price':None}]),400)
        body=self.payload()
        self.post(self.owner,'/api/settings',{'tax_rate':'10'})
        self.post(self.owner,'/api/register/checkout',body,409)
        sales,_,_=self.add_staff('register-cashier',[(1,'sales')]);self.setup_register(sales)
        discounted=self.cart(items=[{'name':'Flowers','price':'10','discount':'1'}])
        self.post(sales,'/api/register/checkout',self.payload(discounted,client=sales),403)
        driver,_,_=self.add_staff('register-driver',[(1,'driver')])
        for path in ['/api/register/context','/api/register/sku?sku=0012','/register']:
            self.assertEqual(driver.get(path).status_code,403)
        self.post(driver,'/api/register/quote',self.cart(),403)
        self.post(driver,'/api/register/checkout',body,403)
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders WHERE source='pos'").fetchone()[0],0)

    def test_exact_sku_lookup_and_touch_register_assets(self):
        self.setup_register()
        with self.main.get_rw() as db:
            db.execute("INSERT INTO catalog(fn_id,sku,name,price) VALUES('sample','000123','Sample',5)")
        self.assertEqual(self.get(self.owner,'/api/register/sku?sku=000123')['product']['sku'],'000123')
        self.get(self.owner,'/api/register/sku?sku=123',404)
        with self.main.get_rw() as db:
            db.execute("INSERT INTO catalog(fn_id,sku,name,price) VALUES('sample-2','abc001','Other',6)")
            db.execute("INSERT INTO catalog(fn_id,sku,name,price) VALUES('sample-3','ABC001','Other',6)")
        self.get(self.owner,'/api/register/sku?sku=abc001',409)
        page=self.owner.get('/register');self.assertEqual(page.status_code,200)
        self.assertIn('script-src',page.headers['Content-Security-Policy'])
        self.assertIn('retail-register.js',page.text)
        for name in ['retail-register.js','retail-register.css','retail-workflow.js','retail-workflow.css']:
            self.assertEqual(self.owner.get('/static/'+name).status_code,200)

    def test_register_quote_and_checkout_follow_fee_tax_setting(self):
        self.setup_register()
        self.post(self.owner,'/api/settings',{'credit_card_fee_enabled':'1','credit_card_fee_rate':'3','tax_credit_card_fee':'0'})
        quote=self.post(self.owner,'/api/register/quote',self.cart())
        self.assertEqual((quote['credit_card_fee'],quote['credit_tax'],quote['credit_total']),('0.64','0.00','22.04'))
        saved=self.post(self.owner,'/api/register/checkout',self.payload(method='credit_card'))
        detail=self.get(self.owner,f"/api/order/{saved['entity_id']}")
        self.assertEqual((detail['cc_fee'],detail['tax'],detail['grand_total']),(.64,1.4,22.04))
        self.post(self.owner,'/api/settings',{'tax_credit_card_fee':'1'})
        self.assertEqual(self.post(self.owner,'/api/register/quote',self.cart())['credit_tax'],'0.04')

    def test_house_charge_and_account_payment_leave_exact_balance(self):
        self.setup_register()
        self.post(self.owner,'/api/register/checkout',self.payload(method='house_account'),400)
        created=self.post(self.owner,'/api/orders',{'new_customer':{'name':'Retail Account','street':'10 Buyer St','city':'Example','state':'SC','zip':'29115'},'items':[{'name':'Starter','price':'10'}],'delivery_charge':'0','charge_to_house_account':True,'order_type':'Walk-In / Taken'})
        cid=self.get(self.owner,f"/api/order/{created['entity_id']}")['customer_id']
        saved=self.post(self.owner,'/api/register/checkout',self.payload(self.cart(customer_id=cid),method='house_account'))
        root=f'/api/collections/accounts/{cid}'
        # Use the same collection endpoints as the embedded register workflow.
        account=self.get(self.owner,root)
        self.assertEqual(account['payable_balance'],32.1)
        control={'amount':'32.10','method':'check','check_number':'0099'}
        quote=self.post(self.owner,root+'/quote',control)
        result=self.post(self.owner,root,{**control,'quote_hash':quote['quote_hash'],'request_key':'retail-account-payment-test'})
        self.assertTrue(result['ok'])
        self.assertEqual(self.get(self.owner,root)['open_balance'],0)
        with self.main.get_db() as db:
            self.assertAlmostEqual(db.execute('SELECT sum(amount) FROM payments WHERE entity_id=?',(saved['entity_id'],)).fetchone()[0],21.4)

    def test_delivery_and_standard_intake_keep_contact_validation(self):
        self.setup_register()
        self.post(self.owner,'/api/register/checkout',self.payload(self.cart(fulfillment='delivery',delivery_charge='5')),400)
        cart=self.cart(fulfillment='delivery',delivery_charge='5',sender={'name':'Sender','address':'1 Main St','phone':'8035550100'},recipient={'name':'Recipient','address':'2 Main St, Example, SC 29115','phone':'8035550101'})
        result=self.post(self.owner,'/api/register/checkout',self.payload(cart))
        detail=self.get(self.owner,f"/api/order/{result['entity_id']}")
        self.assertEqual(detail['delivery_charge'],5)
        self.assertNotEqual(detail['detail_status'],'Taken/Delivered')
        normal=self.owner.post('/api/orders',json={'items':[{'name':'Item','price':'5'}],'payment':{'method':'cash','amount':'5.35'},'delivery_charge':'0','delivery_date':'2026-11-21','order_type':'Walk-In / Pickup','pickup_time':'00:00'})
        self.assertEqual(normal.status_code,400)

    def test_future_pickup_remains_scheduled(self):
        self.setup_register()
        saved=self.post(self.owner,'/api/register/checkout',self.payload(self.cart(delivery_date='2099-11-21')))
        detail=self.get(self.owner,f"/api/order/{saved['entity_id']}")
        self.assertNotEqual(detail['detail_status'],'Taken/Delivered')

    def test_open_account_list_matches_collection_balances_and_refreshes_after_payment(self):
        self.setup_register()
        first=self.post(self.owner,'/api/orders',{'new_customer':{'name':'Zeta Open Account'},'items':[{'name':'Flowers','price':'20'}],'delivery_charge':'0','charge_to_house_account':True,'order_type':'Walk-In / Taken'})
        second=self.post(self.owner,'/api/orders',{'new_customer':{'name':'Alpha Open Account'},'items':[{'name':'Flowers','price':'10'}],'delivery_charge':'0','charge_to_house_account':True,'order_type':'Walk-In / Taken'})
        paid=self.post(self.owner,'/api/orders',{'new_customer':{'name':'Paid Retail Customer'},'items':[{'name':'Flowers','price':'10'}],'delivery_charge':'0','payment':{'method':'cash','amount':'10.70'},'order_type':'Walk-In / Taken'})
        cid=self.get(self.owner,f"/api/order/{second['entity_id']}")['customer_id']
        result=self.get(self.owner,'/api/register/open-accounts')
        self.assertEqual([row['name'] for row in result['rows']],['Alpha Open Account','Zeta Open Account'])
        self.assertEqual(result['balance_cents'],3210)
        for row in result['rows']:
            detail=self.get(self.owner,f"/api/collections/accounts/{row['customer_id']}")
            self.assertEqual(Decimal(row['balance_cents'])/100,Decimal(str(detail['open_balance'])))
            self.assertEqual(Decimal(row['payable_cents'])/100,Decimal(str(detail['payable_balance'])))
        root=f'/api/collections/accounts/{cid}'
        quote=self.post(self.owner,root+'/quote',{'method':'cash','amount':'10.70'})
        self.post(self.owner,root,{'method':'cash','amount':'10.70','quote_hash':quote['quote_hash'],'request_key':'register-account-list-payment'})
        result=self.get(self.owner,'/api/register/open-accounts')
        self.assertEqual(result['total'],1)
        self.assertEqual(result['rows'][0]['balance_cents'],2140)
        self.assertNotEqual(result['rows'][0]['customer_id'],cid)

    def test_open_account_list_requires_collection_permission(self):
        self.setup_register()
        sales,_,_=self.add_staff('list-sales',[(1,'sales')])
        driver,_,_=self.add_staff('list-driver',[(1,'driver')])
        collector,_,_=self.add_staff('list-collector',[(1,'sales'),(1,'collect')])
        self.get(sales,'/api/register/open-accounts',403)
        self.get(driver,'/api/register/open-accounts',403)
        self.assertEqual(self.get(collector,'/api/register/open-accounts')['rows'],[])

    def test_open_account_list_keeps_imported_fees_separate_from_collectable_invoices(self):
        from app import receivables
        self.setup_register()
        created=self.post(self.owner,'/api/orders',{'new_customer':{'name':'Account With Imported Fee'},'items':[{'name':'Flowers','price':'10'}],'delivery_charge':'0','charge_to_house_account':True,'order_type':'Walk-In / Taken'})
        cid=self.get(self.owner,f"/api/order/{created['entity_id']}")['customer_id']
        with self.main.get_rw() as db:
            receivables.save_late_fee_snapshot(db, '2026-11-21', {(f'customer:{cid}', '2026-10-31'): 250})
        detail=self.get(self.owner,f'/api/collections/accounts/{cid}')
        row=self.get(self.owner,'/api/register/open-accounts')['rows'][0]
        self.assertEqual(row['balance_cents'],1320)
        self.assertEqual(row['payable_cents'],1070)
        self.assertEqual(Decimal(row['balance_cents'])/100,Decimal(str(detail['open_balance'])))
        self.assertEqual(Decimal(row['payable_cents'])/100,Decimal(str(detail['payable_balance'])))


