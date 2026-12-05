"""Direct invoice collections must not bypass the selected card processor."""
import unittest
from unittest.mock import patch
from uuid import uuid4
import test_locations as fixtures


class InvoiceCardGuardTests(unittest.TestCase):
    setUp=fixtures.LocationTest.setUp
    client=fixtures.LocationTest.client
    sign_in_temporary=fixtures.LocationTest.sign_in_temporary
    change_temporary_password=fixtures.LocationTest.change_temporary_password
    post=fixtures.LocationTest.post
    get=fixtures.LocationTest.get
    add_staff=fixtures.LocationTest.add_staff

    def test_direct_card_collection_is_not_recorded_in_sandbox_mode(self):
        self.post(self.owner,'/api/staff/register',{'register_id':1})
        order=self.post(self.owner,'/api/orders',{'items':[{'name':'Test flowers','price':'20'}],
            'delivery_charge':'0','order_type':'Walk-In / Taken','charge_to_house_account':True,
            'new_customer':{'name':'Sandbox test account'}})
        eid=order['entity_id']
        with patch.object(self.main,'cardpointe_environment',return_value='uat'):
            result=self.owner.post(f'/api/collections/{eid}',json={'method':'credit_card','amount':'5',
                'request_key':uuid4().hex})
        self.assertEqual(result.status_code,409,result.text)
        with self.main.get_db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM invoice_collections WHERE entity_id=?',(eid,)).fetchone()[0],0)

    def test_direct_card_collection_requires_explicit_external_permission_in_production(self):
        self.post(self.owner,'/api/staff/register',{'register_id':1})
        order=self.post(self.owner,'/api/orders',{'items':[{'name':'Test flowers','price':'20'}],
            'delivery_charge':'0','order_type':'Walk-In / Taken','charge_to_house_account':True,
            'new_customer':{'name':'Production test account'}})
        with patch.object(self.main,'cardpointe_production_enabled',return_value=True), \
             patch.object(self.main,'cardpointe_activation_status',return_value={'allow_external':False}):
            result=self.owner.post(f"/api/collections/{order['entity_id']}",json={'method':'credit_card',
                'amount':'5','request_key':uuid4().hex})
        self.assertEqual(result.status_code,409,result.text)
