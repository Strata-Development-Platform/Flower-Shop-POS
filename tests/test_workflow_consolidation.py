"""Consolidated entry points keep balances, roles and scoped settings intact."""
from contextlib import closing
import json
import unittest
import test_locations


class WorkflowConsolidationTest(unittest.TestCase):
    def setUp(self):
        self.pos=test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.owner,self.main=self.pos.owner,self.pos.main
        self.pos.post(self.owner,'/api/staff/register',{'register_id':1})

    def order(self,name,price='10',cid=None):
        result=self.pos.post(self.owner,'/api/orders',{
            **({'customer_id':cid} if cid else {'new_customer':{'name':name}}),
            'charge_to_house_account':True,'payment_method':'house_account',
            'items':[{'name':'Flowers','price':price}],'delivery_charge':'0'})
        return self.pos.get(self.owner,f"/api/order/{result['entity_id']}")

    def test_legacy_direct_merge_is_retired_and_cannot_change_accounts(self):
        first,second=self.order('First'),self.order('Second')
        with closing(self.main.get_db()) as db:
            before=[dict(row) for row in db.execute('SELECT * FROM customers')]
        self.pos.post(self.owner,f"/api/customer/{first['customer_id']}/link-profile",{'customer_id':second['customer_id']},410)
        with closing(self.main.get_db()) as db:
            self.assertEqual(before,[dict(row) for row in db.execute('SELECT * FROM customers')])
            from app import customer_accounts
            self.assertEqual(customer_accounts.links(db),{})
        sales,_,_=self.pos.add_staff('merge-bypass-sales',[(1,'sales')])
        self.pos.post(sales,f"/api/customer/{first['customer_id']}/link-profile",{'customer_id':second['customer_id']},403)

    def test_due_list_shared_by_register_and_collections_and_scoped_for_collectors(self):
        local=self.order('Local Buyer')
        other=self.order('Other Buyer','20')
        with closing(self.main.get_rw()) as db,db:
            db.execute('UPDATE orders SET selling_location_id=? WHERE entity_id=?',(self.pos.branch,other['entity_id']))
        with closing(self.main.get_db()) as db:
            orders=[dict(row) for row in db.execute('SELECT * FROM orders')]
            payments=[dict(row) for row in db.execute('SELECT * FROM payments')]
        company=self.pos.get(self.owner,'/api/collections/open-accounts')
        self.assertEqual(company,self.pos.get(self.owner,'/api/register/open-accounts'))
        self.assertEqual(company['scope'],'company')
        self.assertEqual(company['balance_cents'],3210)
        collector,_,_=self.pos.add_staff('due-local-collector',[(1,'collect')])
        scoped=self.pos.get(collector,'/api/collections/open-accounts')
        self.assertEqual(scoped['scope'],'location')
        self.assertEqual([row['customer_id'] for row in scoped['rows']],[local['customer_id']])
        self.assertEqual(scoped['balance_cents'],1070)
        self.assertEqual(scoped,self.pos.get(collector,'/api/register/open-accounts'))
        self.pos.get(collector,'/api/reports/accounts-receivable',403)
        driver,_,_=self.pos.add_staff('due-driver',[(1,'driver')])
        self.pos.get(driver,'/api/collections/open-accounts',403)
        with closing(self.main.get_db()) as db:
            self.assertEqual(orders,[dict(row) for row in db.execute('SELECT * FROM orders')])
            self.assertEqual(payments,[dict(row) for row in db.execute('SELECT * FROM payments')])

    def test_due_list_keeps_guest_accounts_and_refreshes_after_collection(self):
        order=self.order('House Buyer')
        with closing(self.main.get_rw()) as db,db:
            db.execute("INSERT INTO orders(entity_id,increment_id,customer_name,customer_email,grand_total,base_grand_total,payment_method,source,selling_location_id) VALUES(100,'G100','Guest Buyer','guest@example.test',15,15,'house_account','clone',1)")
        due=self.pos.get(self.owner,'/api/collections/open-accounts')
        guest=next(row for row in due['rows'] if row['customer_id'] is None)
        self.assertTrue(guest['account_key'].startswith('guest:'))
        key=guest['account_key']
        self.assertEqual(self.pos.get(self.owner,f'/api/collections/accounts/{key}')['open_balance'],15)
        root=f"/api/collections/accounts/{order['customer_id']}"
        quote=self.pos.post(self.owner,root+'/quote',{'method':'cash','amount':'10.70'})
        self.pos.post(self.owner,root,{'method':'cash','amount':'10.70','quote_hash':quote['quote_hash'],'request_key':'consolidated-due-account-payment'})
        self.assertEqual(self.pos.get(self.owner,'/api/collections/open-accounts')['rows'],[guest])

    def test_settings_sources_and_atomic_inheritance_reset(self):
        url='/api/location/settings'
        inherited=self.pos.get(self.owner,url)
        self.assertEqual(inherited['tax_rate']['source'],'inherited')
        original=inherited['tax_rate']['value']
        self.pos.post(self.owner,url,{'tax_rate':'5','delivery_mileage_basis':'round_trip'})
        saved=self.pos.get(self.owner,url)
        self.assertEqual(saved['tax_rate']['source'],'location')
        self.assertEqual(saved['tax_rate']['inherited_value'],original)
        self.pos.post(self.owner,url,{'_inherit':['tax_rate'],'delivery_mileage_basis':'one_way'})
        result=self.pos.get(self.owner,url)
        self.assertEqual(result['tax_rate']['source'],'inherited')
        self.assertEqual(result['tax_rate']['value'],original)
        self.assertEqual(result['delivery_mileage_basis']['value'],'one_way')
        self.pos.post(self.owner,url,{'_inherit':['tax_rate'],'tax_rate':'10'},403)
        manager,_,_=self.pos.add_staff('defaults-manager',[(1,'manager')])
        self.pos.post(manager,url,{'_inherit':['tax_rate']},403)
        self.pos.post(manager,url,{'_inherit':['delivery_mileage_basis']})
        with closing(self.main.get_db()) as db:
            self.assertNotIn('delivery_mileage_basis',json.loads(db.execute('SELECT settings FROM locations WHERE id=1').fetchone()[0]))
            self.assertTrue(db.execute("SELECT 1 FROM audit_log WHERE tbl='locations' AND field='tax_rate' AND old='5' AND new IS NULL").fetchone())

    def test_register_defaults_metadata_tracks_location_and_clears_override(self):
        self.pos.post(self.owner,'/api/location/settings',{'receipt_width':'58'})
        data=self.pos.get(self.owner,'/api/admin/registers')
        self.assertEqual(data['inherited']['receipt_width'],'58')
        row=data['rows'][0]
        url='/api/admin/registers'
        self.pos.post(self.owner,url,{'id':row['id'],'name':row['name'],'active':True,'settings':{'receipt_width':'80'}})
        self.assertEqual(self.pos.get(self.owner,url)['rows'][0]['settings']['receipt_width'],'80')
        self.pos.post(self.owner,url,{'id':row['id'],'name':row['name'],'active':True,'settings':{}})
        self.assertEqual(self.pos.get(self.owner,url)['rows'][0]['settings'],{})
        with closing(self.main.get_db()) as db:
            self.assertEqual(self.main.read_settings(db,location=1,register=row['id'])['receipt_width'],'58')

    def test_intake_customer_edit_retains_old_email_history_using_shared_profile_rules(self):
        original=self.order('History Buyer')
        cid=original['customer_id']
        with closing(self.main.get_rw()) as db,db:
            db.execute("UPDATE customers SET email='old@example.test' WHERE customer_id=?",(cid,))
            db.execute("INSERT INTO orders(entity_id,increment_id,customer_email,grand_total,base_grand_total) VALUES(100,'G100','old@example.test',15,15)")
        profile=self.pos.get(self.owner,'/api/customers/search?q=History')[0]
        result=self.pos.post(self.owner,'/api/orders',{'customer_id':cid,'items':[{'name':'New flowers','price':'5'}],
            'payment_method':'house_account','charge_to_house_account':True,'delivery_charge':'0',
            'customer_update':{'expected_revision':profile['record_revision'],'fields':{'email':'new@example.test'}}})
        detail=self.pos.get(self.owner,f'/api/customer/{cid}')
        self.assertEqual({row['entity_id'] for row in detail['history']['rows']},{original['entity_id'],100,result['entity_id']})
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM customer_contact_versions').fetchone()[0],1)
