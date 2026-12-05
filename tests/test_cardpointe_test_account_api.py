import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import test_locations as fixtures
from app import cardpointe_settings


class SandboxTestAccountApiTests(unittest.TestCase):
    setUp=fixtures.LocationTest.setUp
    client=fixtures.LocationTest.client
    sign_in_temporary=fixtures.LocationTest.sign_in_temporary
    change_temporary_password=fixtures.LocationTest.change_temporary_password
    post=fixtures.LocationTest.post
    get=fixtures.LocationTest.get
    add_staff=fixtures.LocationTest.add_staff

    def test_new_test_account_order_blocks_production_until_removed(self):
        temp=self.enterContext(TemporaryDirectory())
        base=Path(temp)/'config'
        cardpointe_settings.save(base,'uat',{'site':'example-uat','merchant_id':'123','username':'user','password':'test'})
        self.enterContext(patch.object(self.main,'CARDPOINTE_CONFIG',base))
        headers={'origin':'https://pos.example.test'}
        created=self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'Checkout'},headers=headers)
        self.assertEqual(created.status_code,409,created.text)
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'uat'},headers=headers).status_code,200)
        created=self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'Checkout'},headers=headers)
        self.assertEqual(created.status_code,200,created.text)
        cid=created.json()['customer_id']
        order=self.post(self.owner,'/api/orders',{'items':[{'name':'Test flowers','price':'20'}],
            'delivery_charge':'0','order_type':'Walk-In / Taken','charge_to_house_account':True,'customer_id':cid})
        with self.main.get_db() as db:
            self.assertTrue(db.execute('SELECT 1 FROM cardpointe_test_account_orders WHERE entity_id=? AND customer_id=?',
                (order['entity_id'],cid)).fetchone())
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'production'},headers=headers).status_code,409)
        self.assertEqual(self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'Oops','customer_id':1},headers=headers).status_code,400)
