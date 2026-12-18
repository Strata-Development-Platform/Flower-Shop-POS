"""Configurable card-fee tax affects new quotes/payments, never recorded history."""
from contextlib import closing
from uuid import uuid4
import unittest

import test_locations


class CreditCardFeeTaxTest(unittest.TestCase):
    def setUp(self):
        self.pos=test_locations.LocationTest('runTest');self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main,self.owner=self.pos.main,self.pos.owner
        self.pos.post(self.owner,'/api/staff/register',{'register_id':1})
        self.pos.post(self.owner,'/api/settings',{'credit_card_fee_enabled':'1','credit_card_fee_rate':'3'})

    def test_admin_setting_defaults_to_existing_behavior_and_validates_at_shop_and_location(self):
        settings={row['key']:row for row in self.pos.get(self.owner,'/api/settings')}
        self.assertEqual(settings['tax_credit_card_fee']['value'],'1')
        self.assertEqual(settings['tax_credit_card_fee']['kind'],'bool')
        self.pos.post(self.owner,'/api/settings',{'tax_credit_card_fee':'sometimes'},400)
        self.pos.post(self.owner,'/api/location/settings',{'tax_credit_card_fee':'sometimes'},400)
        manager,_,_=self.pos.add_staff('fee-tax-manager',[(1,'manager')])
        self.pos.post(manager,'/api/settings',{'tax_credit_card_fee':'0'},403)
        self.pos.post(manager,'/api/location/settings',{'tax_credit_card_fee':'0'},403)
        self.pos.post(self.owner,'/api/settings',{'tax_credit_card_fee':'0'})
        effective=self.pos.get(self.owner,'/api/location/settings')
        self.assertEqual(effective['tax_credit_card_fee']['value'],'0')
        self.pos.post(self.owner,'/api/location/settings',{'tax_credit_card_fee':'1'})
        effective=self.pos.get(self.owner,'/api/location/settings')
        self.assertEqual(effective['tax_credit_card_fee']['value'],'1')
        self.pos.post(self.owner,'/api/location/settings',{'_inherit':['tax_credit_card_fee']})
        self.assertEqual(self.pos.get(self.owner,'/api/location/settings')['tax_credit_card_fee']['value'],'0')

    def test_checkout_quote_and_recorded_order_keep_fee_and_product_tax_when_fee_tax_is_off(self):
        body={'payment_method':'credit_card','items':[{'name':'Flowers','price':'100'}],
              'delivery_charge':'0','payment':{'method':'credit_card','amount':'107'}}
        on=self.pos.post(self.owner,'/api/orders/quote',body)
        self.assertEqual((on['credit_card_fee'],on['tax'],on['grand_total']),(3.21,7.22,110.43))
        self.pos.post(self.owner,'/api/settings',{'tax_credit_card_fee':'0'})
        off=self.pos.post(self.owner,'/api/orders/quote',body)
        self.assertEqual((off['credit_card_fee'],off['tax'],off['grand_total'],off['payment_total']),(3.21,7,110.21,110.21))
        saved=self.pos.post(self.owner,'/api/orders',{**body,'new_customer':{'name':'Fee Tax Buyer','email':'fee-buyer@example.test'}})
        before=self.pos.get(self.owner,f"/api/order/{saved['entity_id']}")
        self.pos.post(self.owner,'/api/settings',{'tax_credit_card_fee':'1'})
        after=self.pos.get(self.owner,f"/api/order/{saved['entity_id']}")
        self.assertEqual((after['cc_fee'],after['tax'],after['grand_total']),(3.21,7,110.21))
        self.assertEqual(after['payments'],before['payments'])
        self.assertEqual(self.pos.post(self.owner,'/api/orders/quote',body)['grand_total'],110.43)

    def test_one_sale_waiver_removes_only_fee_and_fee_tax(self):
        raw = {'payment_method':'credit_card', 'delivery_charge':0, 'items':[{'name':'Flowers','price':'100'}],
               'payment':{'method':'credit_card','amount':'107'}}
        waived = {**raw, 'waive_credit_card_fee':True}
        quote = self.pos.post(self.owner, '/api/orders/quote', waived)
        self.assertTrue(quote['can_waive_card_fee'])
        self.assertEqual((quote['tax'], quote['credit_card_fee'], quote['grand_total'], quote['payment_total']),
                         (7, 0, 107, 107))
        saved = self.pos.post(self.owner, '/api/orders', {**waived, 'expected_total':107, 'expected_payment_total':107,
            'new_customer':{'name':'Waiver Buyer','email':'waiver@example.test'}})
        detail = self.pos.get(self.owner, f"/api/order/{saved['entity_id']}")
        self.assertEqual((detail['cc_fee'] or 0, detail['tax'], detail['financial']['paid']), (0,7,107))
        self.assertEqual(self.pos.post(self.owner, '/api/orders/quote', raw)['grand_total'], 110.43)
        self.pos.post(self.owner, '/api/orders/quote', {**raw, 'waive_credit_card_fee':'false'}, 400)
        self.pos.post(self.owner, '/api/orders/quote', {**waived, 'payment_method':'cash', 'payment':None}, 400)

    def test_collection_toggle_requotes_preserves_principal_and_keeps_recorded_fee_tax(self):
        saved=self.pos.post(self.owner,'/api/orders',{'payment_method':'house_account','charge_to_house_account':True,
            'items':[{'name':'House flowers','price':'100'}],'delivery_charge':0,
            'new_customer':{'name':'Fee Collection Buyer','email':'fee-account@example.test'}})
        cid=self.pos.get(self.owner,f"/api/order/{saved['entity_id']}")['customer_id']
        root=f'/api/collections/accounts/{cid}'
        control={'method':'credit_card','amount':'30'}
        cash=self.pos.post(self.owner,root+'/quote',{'method':'cash','amount':'30'})
        old=self.pos.post(self.owner,root+'/quote',control)
        self.assertEqual((old['fee_cents'],old['fee_tax_cents'],old['total_cents']),(90,6,3096))
        self.pos.post(self.owner,'/api/location/settings',{'tax_credit_card_fee':'0'})
        self.pos.post(self.owner,root,{**control,'quote_hash':old['quote_hash'],'request_key':uuid4().hex},409)
        self.assertEqual(self.pos.post(self.owner,root+'/quote',{'method':'cash','amount':'30'})['quote_hash'],cash['quote_hash'])
        quote=self.pos.post(self.owner,root+'/quote',control)
        self.assertEqual((quote['fee_cents'],quote['fee_tax_cents'],quote['total_cents']),(90,0,3090))
        payment={**control,'quote_hash':quote['quote_hash'],'request_key':uuid4().hex}
        posted=self.pos.post(self.owner,root,payment)
        self.assertEqual(posted['fee_tax_cents'],0)
        self.assertEqual(self.pos.get(self.owner,root)['open_balance'],77)
        self.pos.post(self.owner,'/api/location/settings',{'tax_credit_card_fee':'1'})
        self.assertTrue(self.pos.post(self.owner,root,payment)['replayed'])
        with closing(self.main.get_db()) as db:
            row=db.execute('SELECT cents,fee_cents,fee_tax_cents FROM invoice_collections WHERE id=?',(posted['collection_id'],)).fetchone()
            self.assertEqual(tuple(row),(3000,90,0))

    def test_untaxed_collection_fee_does_not_require_unrecorded_invoice_tax(self):
        saved=self.pos.post(self.owner,'/api/orders',{'payment_method':'house_account','charge_to_house_account':True,
            'items':[{'name':'House flowers','price':'100'}],'delivery_charge':0,
            'new_customer':{'name':'Unknown Tax Buyer'}})
        cid=self.pos.get(self.owner,f"/api/order/{saved['entity_id']}")['customer_id']
        with closing(self.main.get_rw()) as db,db:
            db.execute('UPDATE orders SET tax=NULL WHERE entity_id=?',(saved['entity_id'],))
        root=f'/api/collections/accounts/{cid}/quote';body={'method':'credit_card','amount':'10'}
        self.pos.post(self.owner,root,body,409)
        self.pos.post(self.owner,'/api/settings',{'tax_credit_card_fee':'0'})
        quote=self.pos.post(self.owner,root,body)
        self.assertEqual((quote['fee_cents'],quote['fee_tax_cents'],quote['total_cents']),(30,0,1030))


if __name__=='__main__':unittest.main()
