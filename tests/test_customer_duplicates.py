"""Reviewed duplicate merges preserve contacts, history and exact financial balances."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
from uuid import uuid4
import tempfile
import unittest
from zipfile import ZipFile

import test_locations
from app import backup_restore, customer_duplicates, customer_accounts, db_schema


class CustomerDuplicatesTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.pos.post(self.owner,'/api/staff/register',{'register_id':1})
        self.endpoint='/api/admin/customer-duplicates'

    def account(self, profile, **extra):
        result=self.pos.post(self.owner,'/api/orders',{'payment_method':'house_account','charge_to_house_account':True,
            'new_customer':profile,'items':[{'name':'Flowers','price':'10'}],'delivery_charge':0,**extra})
        return self.pos.get(self.owner,f"/api/order/{result['entity_id']}")['customer_id'],result['entity_id']

    def preview(self, first, second, **extra):
        return self.pos.post(self.owner,self.endpoint+'/preview',{'primary_id':first,'duplicate_id':second,**extra})

    def merge(self, review, **extra):
        body={key:review[key] for key in ('primary_id','duplicate_id','choices','digest')}
        body.update(confirmed=True,request_key=uuid4().hex,**extra)
        return self.pos.post(self.owner,self.endpoint+'/merge',body),body

    def source_rows(self):
        with closing(self.main.get_db()) as db:
            return {table:[dict(row) for row in db.execute(f'SELECT * FROM {table} ORDER BY rowid')] for table in
                    ('orders','payments','invoice_collections','invoice_adjustments','store_credit_entries','proposal_payments')}

    def batch_preview(self, groups):
        return self.pos.post(self.owner,self.endpoint+'/batch-preview',{'groups':groups})

    def test_bulk_merge_preserves_separate_groups_all_balances_and_idempotent_retry(self):
        ids=[self.account({'name':name,'email':f'person{i}@example.test'})[0] for i,name in enumerate(
            ('Alpha One','Alpha Two','Alpha Three','Beta One','Beta Two'))]
        groups=[{'primary_id':ids[0],'duplicate_ids':ids[1:3],'choices':{'name':ids[2]}},
                {'primary_id':ids[4],'duplicate_ids':[ids[3]],'choices':{}}]
        original=self.source_rows()
        review=self.batch_preview(groups)
        self.assertFalse(review['blocked'])
        self.assertEqual(review['merge_count'],3)
        self.assertEqual([group['combined']['open_balance_cents'] for group in review['groups']],[3210,2140])
        with closing(self.main.get_db()) as db:
            self.assertEqual(customer_accounts.links(db),{})
            self.assertEqual(db.execute('SELECT count(*) FROM customer_merge_history').fetchone()[0],0)
        body={'groups':groups,'digest':review['digest'],'confirmed':True,'request_key':uuid4().hex}
        result=self.pos.post(self.owner,self.endpoint+'/batch-merge',body)
        self.assertEqual(result['merge_count'],3)
        self.assertEqual(original,self.source_rows())
        self.assertTrue(self.pos.post(self.owner,self.endpoint+'/batch-merge',body)['replayed'])
        self.assertEqual(self.pos.get(self.owner,f'/api/customer/{ids[2]}')['customer_id'],ids[0])
        self.assertEqual(self.pos.get(self.owner,f'/api/customer/{ids[3]}')['customer_id'],ids[4])
        self.assertEqual(self.pos.get(self.owner,f'/api/customer/{ids[0]}')['name'],'Alpha Three')
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM customer_merge_history').fetchone()[0],3)

    def test_bulk_merge_rejects_changed_balances_and_rolls_back_entire_selection(self):
        pairs=[self.account({'name':f'Account {i}'}) for i in range(4)]
        groups=[{'primary_id':pairs[i][0],'duplicate_ids':[pairs[i+1][0]]} for i in (0,2)]
        review=self.batch_preview(groups)
        self.pos.post(self.owner,f'/api/collections/{pairs[-1][1]}',{'method':'cash','amount':'1','request_key':uuid4().hex})
        body={'groups':groups,'digest':review['digest'],'confirmed':True,'request_key':uuid4().hex}
        self.pos.post(self.owner,self.endpoint+'/batch-merge',body,409)
        with closing(self.main.get_db()) as db:
            self.assertEqual(customer_accounts.links(db),{})
            self.assertEqual(db.execute('SELECT count(*) FROM customer_merge_history').fetchone()[0],0)
        # A later group failure cannot leave earlier groups linked.
        invalid=[groups[0],{'primary_id':pairs[2][0],'duplicate_ids':[999999]}]
        self.pos.post(self.owner,self.endpoint+'/batch-preview',{'groups':invalid},400)
        with closing(self.main.get_db()) as db:
            self.assertEqual(customer_accounts.links(db),{})

    def test_bulk_validation_blockers_and_nonadmins_never_merge_any_accounts(self):
        ids=[self.account({'name':f'Person {i}','email':'shared@example.test' if i>1 else ''})[0] for i in range(4)]
        self.pos.post(self.owner,'/api/orders',{'payment_method':'cash','customer_name':'Guest',
            'customer_email':'shared@example.test','items':[{'name':'Flowers','price':'5'}]})
        groups=[{'primary_id':ids[i],'duplicate_ids':[ids[i+1]]} for i in (0,2)]
        review=self.batch_preview(groups)
        self.assertTrue(review['blocked'])
        self.pos.post(self.owner,self.endpoint+'/batch-merge',{'groups':groups,'digest':review['digest'],
            'confirmed':True,'request_key':uuid4().hex},409)
        self.pos.post(self.owner,self.endpoint+'/batch-preview',{'groups':[groups[0],groups[0]]},400)
        for duplicates in ([],[ids[0]],[ids[1],ids[1]],[True],'all'):
            self.pos.post(self.owner,self.endpoint+'/preview',{'primary_id':ids[0],'duplicate_ids':duplicates},400)
        client,_,_=self.pos.add_staff('bulk-sales',[(1,'sales')])
        for operation in ('batch-preview','batch-merge'):
            self.pos.post(client,self.endpoint+'/'+operation,{'groups':groups},403)
        with closing(self.main.get_db()) as db:
            self.assertEqual(customer_accounts.links(db),{})

    def test_larger_pages_and_all_matching_pairs_are_available(self):
        with closing(self.main.get_rw()) as db,db:
            db.executemany('INSERT INTO customers(customer_id,name,phone) VALUES(?,?,?)',
                [(i+100,'Duplicate Person','8035550100') for i in range(12)])
        default=self.pos.get(self.owner,self.endpoint)
        self.assertEqual((len(default['rows']),default['total'],default['page_size']),(50,66,50))
        page=self.pos.get(self.owner,self.endpoint+'?page_size=25&page=2')
        self.assertEqual((len(page['rows']),page['page']),(25,2))
        for size in ('100','250','all'):
            rows=self.pos.get(self.owner,self.endpoint+'?page_size='+size)
            self.assertEqual(len(rows['rows']),66)
        self.pos.get(self.owner,self.endpoint+'?page_size=bad',400)
        self.pos.get(self.owner,self.endpoint+'?page_size=999999',400)

    def test_normalized_names_home_cell_phones_and_addresses_find_candidates_but_separate_units_do_not(self):
        profiles=[{'name':'Jordan Éxample','phone_cell':'+1 (803) 555-0123','street':'12 Main Street\nSuite 4','city':'Orangeburg','state':'SC','zip':'29115-1234'},
                  {'name':'Example, Jordan','phone':'803.555.0123','street':'12 Main St\nSte 4','city':'Orangeburg','state':'SC','zip':'29115'},
                  {'name':'Taylor Other','phone':'8035550999','street':'12 Main St\nSte 5','city':'Orangeburg','state':'SC','zip':'29115'}]
        ids=[self.account(profile)[0] for profile in profiles]
        rows=self.pos.get(self.owner,self.endpoint)['rows']
        pair=next(row for row in rows if {row['primary']['customer_id'],row['duplicate']['customer_id']}==set(ids[:2]))
        self.assertEqual(pair['reasons'],['Same billing address','Same name','Same phone'])
        self.assertEqual(pair['confidence'],'Strong match')
        self.assertFalse(any(ids[2] in (row['primary']['customer_id'],row['duplicate']['customer_id']) for row in rows))
        self.assertEqual(self.pos.get(self.owner,self.endpoint+'?q=8035550123')['total'],1)
        self.assertEqual(self.pos.get(self.owner,self.endpoint+'?q=NoSuchName')['total'],0)

    def test_imported_multiline_billing_addresses_with_names_and_country_match_structured_addresses(self):
        first,_=self.account({'name':'Sam Sender','street':'12 Main Street\nSuite 4','city':'Orangeburg','state':'SC','zip':'29115','country':'US'})
        second,_=self.account({'name':'Samuel Different'})
        with closing(self.main.get_rw()) as db,db:
            db.execute('UPDATE customers SET billing_raw=? WHERE customer_id=?',('Samuel Different\nExample Company\n12 Main St\nSte 4\nOrangeburg, SC 29115\nUSA',second))
        rows=self.pos.get(self.owner,self.endpoint)['rows']
        self.assertTrue(any('Same billing address' in row['reasons'] for row in rows))

    def test_merge_is_explicit_lossless_and_keeps_exact_receivables_credit_and_original_money_rows(self):
        first, eid=self.account({'name':'Jordan Example','email':'old@example.test','phone':'8035550111','street':'10 Old Road'})
        second, other=self.account({'name':'Jordan Examples','email':'new@example.test','phone_home':'8035550222','phone_cell':'8035550333','street':'42 New Street','city':'Orangeburg','state':'SC','zip':'29115'})
        collected=self.pos.post(self.owner,f'/api/collections/{eid}',{'amount':'5','method':'cash','request_key':uuid4().hex})
        self.pos.post(self.owner,f'/api/collections/{eid}/adjustments',{'kind':'refund','collection_id':collected['collection_id'],
            'amount':'2','reason':'Returned item','request_key':uuid4().hex})
        self.pos.post(self.owner,'/api/orders',{'customer_id':second,'payment_method':'cash',
            'items':[{'name':'Extra','price':'10'}],'delivery_charge':0,'payment':{'method':'cash','amount':'20'},
            'allow_store_credit':True,'store_credit_cents':930})
        with closing(self.main.get_rw()) as db,db:
            db.execute("UPDATE customers SET fax='8035550777',vat='SOURCE-TAX-REF' WHERE customer_id=?",(first,))
        original=self.source_rows()
        review=self.preview(first,second,choices={'name':second,'email':second,'billing_address':second})
        self.assertFalse(review['blockers'])
        self.assertEqual(review['combined']['open_balance_cents'],1840)
        self.assertEqual(review['combined']['store_credit_cents'],930)
        # Preview must leave no changes behind.
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM customer_merge_history').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM customer_contact_versions').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT name FROM customers WHERE customer_id=?',(first,)).fetchone()[0],'Jordan Example')
        result,body=self.merge(review)
        self.assertEqual(original,self.source_rows())
        self.assertEqual(result['combined'],review['combined'])
        replay=self.pos.post(self.owner,self.endpoint+'/merge',body)
        self.assertTrue(replay['replayed'])
        with closing(self.main.get_db()) as db:
            customer=dict(db.execute('SELECT * FROM customers WHERE customer_id=?',(first,)).fetchone())
            self.assertEqual((customer['name'],customer['email'],customer['phone_home'],customer['fax'],customer['vat']),
                             ('Jordan Examples','new@example.test','8035550222','8035550777','SOURCE-TAX-REF'))
            self.assertEqual(db.execute('SELECT count(*) FROM customer_merge_history').fetchone()[0],1)
        for query in ('old@example.test','8035550111','8035550222','Jordan Example'):
            rows=self.pos.get(self.owner,'/api/customers/search?q='+query)
            self.assertEqual(rows[0]['customer_id'],first)
        self.assertEqual(self.pos.get(self.owner,self.endpoint)['total'],0)
        history=self.pos.get(self.owner,'/api/admin/customer-merge-history')['rows'][0]
        self.assertEqual(history['snapshot']['profiles'][0]['name'],'Jordan Example')
        self.assertEqual(history['snapshot']['profiles'][0]['email'],'old@example.test')
        detail=self.pos.get(self.owner,f'/api/customer/{second}')
        self.assertEqual(detail['customer_id'],first)
        self.assertEqual(detail['linked_profiles'],2)
        self.assertIn('old@example.test',{member['email'] for member in detail['members']})

    def test_new_payment_or_changed_contacts_invalidate_the_review_and_wrong_sources_never_write(self):
        first,eid=self.account({'name':'Alex Example','phone':'8035550100'})
        second,_=self.account({'name':'Alex Example','phone':'8035550100'})
        review=self.preview(first,second)
        self.pos.post(self.owner,f'/api/collections/{eid}',{'method':'cash','amount':'1','request_key':uuid4().hex})
        payload={key:review[key] for key in ('primary_id','duplicate_id','choices','digest')}
        payload.update(confirmed=True,request_key=uuid4().hex)
        self.pos.post(self.owner,self.endpoint+'/merge',payload,409)
        third,_=self.account({'name':'Other Person'})
        self.pos.post(self.owner,self.endpoint+'/preview',{'primary_id':first,'duplicate_id':second,'choices':{'phone':third}},400)
        self.pos.post(self.owner,self.endpoint+'/preview',{'primary_id':first,'duplicate_id':first},400)
        self.pos.post(self.owner,self.endpoint+'/merge',{**payload,'confirmed':False},400)
        self.pos.post(self.owner,self.endpoint+'/preview',{'primary_id':first,'duplicate_id':second,'choices':{'total_paid':first}},400)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM customer_merge_history').fetchone()[0],0)
        fresh=self.preview(first,second)
        self.merge(fresh)
        self.pos.post(self.owner,self.endpoint+'/merge',{**payload,'request_key':uuid4().hex},409)

    def test_shared_email_guest_orders_require_review_and_cannot_be_silently_reassigned(self):
        first,_=self.account({'name':'Robin One','email':'shared@example.test'})
        second,_=self.account({'name':'Robin Two','email':'shared@example.test'})
        guest=self.pos.post(self.owner,'/api/orders',{'payment_method':'cash','customer_name':'Guest',
            'customer_email':'shared@example.test','items':[{'name':'Guest flowers','price':'5'}]})['entity_id']
        review=self.preview(first,second)
        self.assertTrue(review['blockers'])
        self.assertIn(guest,review['additional_order_ids'])
        payload={key:review[key] for key in ('primary_id','duplicate_id','choices','digest')}
        self.pos.post(self.owner,self.endpoint+'/merge',{**payload,'confirmed':True,'request_key':uuid4().hex},409)

    def test_admin_only_even_for_company_bookkeepers_and_location_managers(self):
        first,_=self.account({'name':'Admin Only'})
        second,_=self.account({'name':'Admin Only'})
        for username,grants,company in [('merge-sales',[(1,'sales')],None),('merge-manager',[(1,'manager')],None),('merge-books',[], 'bookkeeper')]:
            client,_,_=self.pos.add_staff(username,grants,company)
            self.pos.get(client,self.endpoint,403)
            self.pos.get(client,'/api/admin/customer-merge-history',403)
            self.pos.post(client,self.endpoint+'/preview',{'primary_id':first,'duplicate_id':second},403)
            self.pos.post(client,self.endpoint+'/merge',{'primary_id':first,'duplicate_id':second},403)

    def test_merging_existing_groups_preserves_all_aliases_and_original_contact_versions(self):
        first,_=self.account({'name':'Family First','phone':'8035550100'})
        second,_=self.account({'name':'Family Second','phone':'8035550100','email':'second@example.test'})
        third,_=self.account({'name':'Family Third','phone':'8035550100'})
        self.merge(self.preview(first,second,choices={'name':second}))
        result,_=self.merge(self.preview(third,first))
        self.assertEqual(result['combined']['order_count'],3)
        self.assertEqual(result['combined']['profile_count'],3)
        self.assertEqual(result['combined']['open_balance_cents'],3210)
        for old in (first,second):
            self.assertEqual(self.pos.get(self.owner,f'/api/customer/{old}')['customer_id'],third)
        self.assertEqual(self.pos.get(self.owner,'/api/customers/search?q=Family%20First')[0]['customer_id'],third)

    def test_merge_records_and_alternate_contacts_survive_backup_and_old_backups_remain_compatible(self):
        with closing(self.main.get_rw()) as db,db:
            db.executescript(Path('src/schema_reference.sql').read_text())
        first,_=self.account({'name':'Original Name','email':'original@example.test'})
        second,_=self.account({'name':'Replacement Name'})
        self.merge(self.preview(first,second,choices={'name':second}))
        for old in (False,True):
            if old:
                with closing(self.main.get_rw()) as db,db:
                    db.execute('DROP TABLE customer_merge_history')
                    db.execute('DROP TABLE customer_contact_versions')
            with tempfile.TemporaryDirectory() as temp:
                root=Path(temp);destination=root/'records.zip'
                with closing(self.main.get_db()) as db:
                    backup_restore.create(db,destination,['records'],root,root,root,root/'missing.css')
                content=BytesIO(destination.read_bytes())
            with ZipFile(content) as archive:
                manifest=backup_restore.read_manifest(archive)
                with closing(self.main.get_rw()) as db,db:
                    db_schema.initialize(db)
                    backup_restore.restore(db,archive,manifest,['records'],self.main.audit,'merge restore')
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM customer_merge_history').fetchone()[0],0 if old else 1)
                self.assertEqual(db.execute('SELECT count(*) FROM customer_contact_versions').fetchone()[0],0 if old else 1)


if __name__=='__main__': unittest.main()
