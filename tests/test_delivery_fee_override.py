"""Manual delivery fees keep authoritative totals and signed delivery-area checks."""
from contextlib import closing
from uuid import uuid4
from unittest.mock import patch
import unittest
import test_locations


class DeliveryFeeOverrideTest(unittest.TestCase):
    def setUp(self):
        self.pos=test_locations.LocationTest('runTest');self.pos.setUp();self.addCleanup(self.pos.doCleanups)
        self.main,self.owner=self.pos.main,self.pos.owner
        self.pos.post(self.owner,'/api/location/settings',{'delivery_distance_enabled':'1','delivery_default':'10',
            'delivery_local_miles':'5','delivery_cutoff_miles':'25','delivery_extra_mile_fee':'2'})
        self.seller,_,_=self.pos.add_staff('delivery-fee-seller',[(1,'sales')])
        self.address='20 Recipient Street, Example, SC 29115'

    def route(self,client=None,distances=(1000,1100)):
        with patch.object(self.main.delivery_routing,'driving_distances',return_value=distances):
            return self.pos.post(client or self.seller,'/api/delivery/quote',{'address':self.address})

    def body(self,**extra):
        return {'payment_method':'cash','order_type':'Phone / Delivery','items':[{'name':'Arrangement','price':'20'}],
                'shipping_address':self.address,'delivery_route_quote':self.route()['token'],
                'delivery_date':'2026-11-23','delivery_charge':'4.25',**extra}

    def test_sales_staff_can_save_an_explicit_fee_override_and_the_saved_quote_totals_match(self):
        self.pos.post(self.owner,'/api/settings',{'tax_delivery':'1'})
        body=self.body(delivery_fee_override=True)
        quote=self.pos.post(self.seller,'/api/orders/quote',body)
        result=self.pos.post(self.seller,'/api/orders',{**body,'expected_total':quote['grand_total'],'expected_payment_total':0})
        order=self.pos.get(self.seller,f"/api/order/{result['entity_id']}")
        self.assertEqual(order['delivery_charge'],4.25)
        self.assertEqual(order['grand_total'],quote['grand_total'])
        self.assertEqual(order['estimated_round_trip_miles'],1.3)
        with closing(self.main.get_db()) as db:
            audit=db.execute("SELECT old,new FROM audit_log WHERE tbl='orders' AND row_id=? AND field='delivery_fee_override'",(str(result['entity_id']),)).fetchone()
            self.assertEqual((audit['old'],audit['new']),('10.0','4.25'))
        # An old client without the explicit override still gets the signed calculated charge.
        old=self.pos.post(self.seller,'/api/orders',self.body())
        self.assertEqual(self.pos.get(self.seller,f"/api/order/{old['entity_id']}")['delivery_charge'],10)

    def test_zero_is_allowed_but_invalid_or_blank_manual_fees_cannot_create_orders(self):
        valid=self.body(delivery_fee_override=True,delivery_charge='0')
        saved=self.pos.post(self.seller,'/api/orders',valid)
        self.assertEqual(self.pos.get(self.seller,f"/api/order/{saved['entity_id']}")['delivery_charge'],0)
        for value in ('',None,'-1','NaN','Infinity',{}):
            self.pos.post(self.seller,'/api/orders/quote',{**valid,'delivery_charge':value},400)
            self.pos.post(self.seller,'/api/orders',{**valid,'delivery_charge':value},400)
        for value in ('yes',1,None):
            self.pos.post(self.seller,'/api/orders/quote',{**valid,'delivery_fee_override':value},400)
            self.pos.post(self.seller,'/api/orders',{**valid,'delivery_fee_override':value},400)

    def test_manual_fee_cannot_bypass_cutoff_manager_permission_or_signed_route_validation(self):
        far=self.route(distances=(50000,50000))
        body=self.body(delivery_fee_override=True,delivery_charge='5',delivery_route_quote=far['token'])
        self.pos.post(self.seller,'/api/orders',body,400)
        self.pos.post(self.seller,'/api/orders',{**body,'delivery_route_override':True},403)
        approved=self.pos.post(self.owner,'/api/orders',{**body,'delivery_route_override':True})
        self.assertEqual(self.pos.get(self.owner,f"/api/order/{approved['entity_id']}")['delivery_charge'],5)
        self.pos.post(self.seller,'/api/orders',{**self.body(delivery_fee_override=True),'delivery_route_quote':None},400)
        self.pos.post(self.seller,'/api/orders',{**self.body(delivery_fee_override=True),'shipping_address':'21 Different Road'},400)

    def test_override_and_checkout_reference_replay_cannot_charge_or_save_twice(self):
        self.pos.post(self.owner,'/api/staff/register',{'register_id':1})
        body=self.body(delivery_fee_override=True,request_key=uuid4().hex,payment={'method':'cash','amount':'10'})
        quote=self.pos.post(self.owner,'/api/orders/quote',body)
        body.update(expected_total=quote['grand_total'],expected_payment_total=quote['payment_total'])
        saved=self.pos.post(self.owner,'/api/orders',body)
        self.assertEqual(self.pos.post(self.owner,'/api/orders',body),saved)
        self.pos.post(self.owner,'/api/orders',{**body,'delivery_charge':'3'},409)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM payments WHERE entity_id=?',(saved['entity_id'],)).fetchone()[0],1)

    def test_register_quotes_and_checkout_keep_manual_delivery_fees_and_totals(self):
        self.pos.post(self.owner,'/api/staff/register',{'register_id':1})
        route=self.route(self.owner)
        cart={'items':[{'name':'Flowers','price':'20'}],'fulfillment':'delivery','delivery_date':'2026-11-23',
            'sender':{'name':'Buyer','phone':'8035550100','address':'10 Buyer Road'},
            'recipient':{'name':'Recipient','phone':'8035550111','address':self.address},
            'delivery_charge':'4.25','delivery_route_quote':route['token'],'delivery_fee_override':True}
        quote=self.pos.post(self.owner,'/api/register/quote',cart)
        self.assertEqual(quote['delivery_charge'],'4.25')
        saved=self.pos.post(self.owner,'/api/register/checkout',{**cart,'method':'cash','payment_amount':quote['base_total'],
            'cash_given':quote['base_total'],'expected_total':quote['base_total'],
            'expected_payment_total':quote['base_total'],'request_key':uuid4().hex})
        self.assertEqual(self.pos.get(self.owner,f"/api/order/{saved['entity_id']}")['delivery_charge'],4.25)
        self.assertEqual(self.pos.post(self.owner,'/api/register/quote',{**cart,'delivery_fee_override':False})['delivery_charge'],'10.00')
        self.pos.post(self.owner,'/api/register/quote',{**cart,'delivery_fee_override':True,'delivery_charge':''},400)


if __name__=='__main__':unittest.main()
