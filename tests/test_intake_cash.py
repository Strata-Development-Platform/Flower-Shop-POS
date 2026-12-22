"""Customer edits and cash change must preserve account identity and money applied."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
import tempfile
from zipfile import ZipFile
from uuid import uuid4
import unittest

import test_locations
from app import cash_tender, receipt_printing, location_api, backup_restore, db_schema


class IntakeCashTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.pos.post(self.owner, '/api/staff/register', {'register_id': 1})

    def order(self, **extra):
        return {'payment_method':'cash','items':[{'name':'Flowers','price':'10'}], 'delivery_charge':'0',
                'new_customer':{'name':'Contact Buyer','phone':'8035550100','street':'10 First Road'},
                'payment':{'method':'cash','amount':'10.70'}, **extra}

    def save(self, **extra):
        return self.pos.post(self.owner, '/api/orders', self.order(**extra))

    def profile(self):
        return self.pos.get(self.owner, '/api/customers/search?q=Contact')[0]

    def test_selected_customer_edits_are_explicit_atomic_audited_and_keep_identity(self):
        first = self.save()
        original = self.profile()
        cid = original['customer_id']
        # Order-only edits must not rewrite the account.
        second = self.save(customer_id=cid,new_customer=None,customer_name='Order contact',sender_name='Order contact')
        self.assertEqual(self.profile()['name'], 'Contact Buyer')
        update = {'expected_revision':original['record_revision'],
                  'fields':{'name':'Contact Updated','street':'42 New Road','city':'Orangeburg',
                            'state':'SC','zip':'29115','phone_home':'8035550200','phone_cell':'8035550300'}}
        body = self.order(customer_id=cid,new_customer=None,customer_name='Contact Updated',
                          customer_update=update,request_key=uuid4().hex,cash_received='20',
                          sender_name='Contact Updated',sender_address='42 New Road',sender_phone='8035550100',
                          sender_phone_home='8035550200',sender_phone_cell='8035550300')
        result = self.pos.post(self.owner,'/api/orders',body)
        self.assertEqual(self.pos.post(self.owner,'/api/orders',body), result)
        with closing(self.main.get_db()) as db:
            saved = dict(db.execute('SELECT * FROM customers WHERE customer_id=?',(cid,)).fetchone())
            self.assertEqual(saved['phone_cell'],'8035550300')
            self.assertIn('42 New Road',saved['billing_raw'])
            self.assertEqual(db.execute('SELECT count(*) FROM customers').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE customer_id=?',(cid,)).fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM audit_log WHERE tbl='customers' AND row_id=? AND field='phone_home'",(str(cid),)).fetchone()[0],1)
        for phone in ('803-555-0200','8035550300'):
            found = self.pos.get(self.owner,'/api/customers/search?q='+phone)
            self.assertEqual(found[0]['customer_id'], cid)
        detail = self.pos.get(self.owner,f'/api/customer/{cid}')
        self.assertEqual(detail['phone_home'],'8035550200')
        order = self.pos.get(self.owner,f"/api/order/{result['entity_id']}")
        self.assertEqual(order['sender_phone_cell'],'8035550300')
        self.assertIn('Home: 8035550200',order['sender_text'])
        self.assertEqual(detail['order_count'],3)
        self.assertNotEqual(self.profile()['record_revision'],original['record_revision'])
        self.assertEqual((result['cash_received_cents'],result['cash_change_cents']),(2000,930))
        # A stale contact edit must roll back the entire new order and payment.
        self.pos.post(self.owner,'/api/orders',{**body,'request_key':uuid4().hex},409)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE customer_id=?',(cid,)).fetchone()[0],3)

    def test_contact_patch_rejects_financial_fields_and_rolls_back_when_checkout_fails(self):
        self.save()
        original = self.profile()
        cid = original['customer_id']
        for fields in ({'name':''},{'total_paid':'0'},{'phone_cell':[]},{'name':'a\x00b'}):
            self.pos.post(self.owner,'/api/orders',self.order(customer_id=cid,new_customer=None,
                customer_update={'expected_revision':original['record_revision'],'fields':fields}),409)
        self.pos.post(self.owner,'/api/orders',self.order(customer_id=cid,new_customer=None,
            customer_update={'expected_revision':original['record_revision'],'fields':{'name':'Not saved'}},cash_received='1'),400)
        self.assertEqual(self.profile()['name'],'Contact Buyer')
        self.pos.post(self.owner,'/api/orders',self.order(new_customer={'name':'Other','phone_cell':[]}),400)
        driver, _, _ = self.pos.add_staff('contact-driver',[(1,'driver')])
        self.pos.post(driver,'/api/orders',self.order(customer_id=cid,new_customer=None,
            customer_update={'expected_revision':original['record_revision'],'fields':{'name':'Forbidden'}}),403)

    def test_cash_change_is_not_overpayment_and_partial_payments_stay_partial(self):
        for amount, received, change, due in [('10.70','20',930,0),('5','20',1500,5.7),('10.70','10.70',0,0)]:
            result = self.save(payment={'method':'cash','amount':amount},cash_received=received)
            order = self.pos.get(self.owner,f"/api/order/{result['entity_id']}")
            self.assertEqual(result['cash_change_cents'],change)
            self.assertEqual(order['financial']['paid'],float(amount))
            self.assertEqual(order['financial']['due'],due)
            self.assertEqual(order['store_credit_issued'],0)
            self.assertEqual(order['payments'][0]['cash_received_cents'],round(float(received)*100))
            html = self.owner.get(f"/print/{result['entity_id']}/receipt").text
            self.assertIn('Cash received $'+format(float(received),'.2f'),html)
            self.assertIn('Change $'+format(change/100,'.2f'),html)
            printer = receipt_printing.configuration({'receipt_mode':'network','receipt_address':'192.168.1.20'})
            printed = receipt_printing.format_receipt(printer,{},order)
            self.assertIn(b'Cash received',printed)
            self.assertIn(b'Change',printed)
        for received in ('1','-5','NaN',{},'Infinity'):
            self.pos.post(self.owner,'/api/orders',self.order(cash_received=received),400)
        self.pos.post(self.owner,'/api/orders',self.order(payment=None,cash_received='20'),400)
        check = self.save(payment_method='check',payment={'method':'check','amount':'10.70'},cash_received='20')
        self.assertNotIn('cash_change_cents',check)

    def test_cash_new_customer_phones_and_matching_survive_lookup(self):
        self.save(new_customer={'name':'Contact Buyer','phone':'8035550100','phone_home':'8035550222','phone_cell':'8035550333'})
        for phone in ('8035550222','8035550333'):
            matches = self.pos.get(self.owner,'/api/customers/matches?phone='+phone)
            self.assertEqual(matches['rows'][0]['customer_id'],self.profile()['customer_id'])
            self.assertEqual(matches['rows'][0]['phone_cell'],'8035550333')
            self.assertIn('record_revision',matches['rows'][0])

    def test_account_collection_cash_is_saved_once_for_all_allocations_and_retried_safely(self):
        first = self.save(payment_method='house_account',charge_to_house_account=True,payment=None)
        cid = self.profile()['customer_id']
        self.save(customer_id=cid,new_customer=None,payment_method='house_account',charge_to_house_account=True,payment=None)
        endpoint = f'/api/collections/accounts/{cid}'
        payment = {'method':'cash','amount':'21.40','cash_received':'30'}
        quote = self.pos.post(self.owner, endpoint+'/quote',payment)
        payload = {**payment,'quote_hash':quote['quote_hash'],'request_key':uuid4().hex}
        self.pos.post(self.owner,endpoint,{**payload,'cash_received':'1'},400)
        result = self.pos.post(self.owner,endpoint,payload)
        self.assertEqual((result['cash_received_cents'],result['cash_change_cents']),(3000,860))
        self.assertEqual(result['balance_cents'],0)
        self.assertTrue(self.pos.post(self.owner,endpoint,payload)['replayed'])
        self.pos.post(self.owner,endpoint,{**payload,'cash_received':'40'},409)
        with closing(self.main.get_db()) as db:
            rows = db.execute("SELECT p.* FROM payments p JOIN invoice_collections c ON c.payment_id=p.id WHERE c.account_request_key=?",(payload['request_key'],)).fetchall()
            self.assertEqual(sum(row['cash_received_cents'] or 0 for row in rows),3000)
            collection = db.execute('SELECT c.*,o.increment_id,a.response FROM invoice_collections c JOIN orders o USING(entity_id) JOIN account_collection_requests a ON a.request_key=c.account_request_key WHERE c.id=?',(result['collection_id'],)).fetchone()
            order = location_api.collection_receipt_order(db,collection)
            self.assertEqual(order['cash_change_cents'],860)

    def test_single_invoice_and_ticket_cash_receipts_do_not_turn_change_into_credit(self):
        saved = self.save(payment_method='house_account',charge_to_house_account=True,payment=None)
        eid = saved['entity_id']
        body = {'method':'cash','amount':'10.70','cash_received':'20','request_key':uuid4().hex}
        endpoint = f'/api/collections/{eid}'
        result = self.pos.post(self.owner,endpoint,body)
        self.assertEqual(result['cash_change_cents'],930)
        self.assertEqual(self.pos.post(self.owner,endpoint,body)['cash_change_cents'],930)
        self.pos.post(self.owner,endpoint,{**body,'cash_received':'30'},409)
        unpaid_ticket = self.order()
        del unpaid_ticket['payment']  # Older unpaid order with a cash label and no payment fields.
        unpaid = self.pos.post(self.owner, '/api/orders', unpaid_ticket)['entity_id']
        endpoint = f'/api/order/{unpaid}/payment-type'
        preview = self.pos.get(self.owner,endpoint)
        payload = {'method':'cash','mark_paid':True,'digest':preview['digest'],'reason':'Cash collected','cash_received':'20'}
        self.pos.post(self.owner,endpoint,{**payload,'cash_received':'1'},400)
        paid = self.pos.post(self.owner,endpoint,payload)
        self.assertEqual(paid['cash_change_cents'],930)
        self.assertEqual(self.pos.get(self.owner,f'/api/order/{unpaid}')['financial']['paid'],10.7)
        partial = self.save(payment={'method':'cash','amount':'5'},cash_received='20')['entity_id']
        endpoint = f'/api/order/{partial}/payment-type'
        preview = self.pos.get(self.owner,endpoint)
        self.pos.post(self.owner,endpoint,{'method':'cash','mark_paid':True,'digest':preview['digest'],
            'reason':'Balance collected','cash_received':'10'})
        order = self.pos.get(self.owner,f'/api/order/{partial}')
        self.assertEqual((order['cash_received_cents'],order['cash_tender_cents'],order['cash_change_cents']),(3000,1070,1930))


    def test_proposal_cash_change_and_explicit_credit_are_independent(self):
        pid = self.pos.post(self.owner,'/api/proposals',{'type':'event','title':'Cash event','new_customer':{'name':'Event Buyer'}})['entity_id']
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE proposals SET grand_total=25,total_paid_amount=0 WHERE entity_id=?',(pid,))
        endpoint = f'/api/proposal/{pid}/payments'
        body = {'method':'cash','amount':'25','cash_received':'40','request_id':uuid4().hex}
        self.pos.post(self.owner,endpoint,{**body,'cash_received':'1'},400)
        result = self.pos.post(self.owner,endpoint,body)
        self.assertEqual((result['total_paid_amount'],result['cash_change_cents']),(25,1500))
        self.assertEqual(self.pos.post(self.owner,endpoint,body)['id'],result['id'])
        self.pos.post(self.owner,endpoint,{**body,'cash_received':'50'},409)
        row = self.pos.get(self.owner,endpoint)['rows'][0]
        self.assertEqual((row['cash_received_cents'],row['cash_change_cents'],row['store_credit_issued']),(4000,1500,0))


    def test_phone_and_cash_evidence_survive_records_backup_and_legacy_backups_restore(self):
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path('src/schema_reference.sql').read_text())
        saved = self.save(new_customer={'name':'Contact Buyer','phone_home':'8035550222','phone_cell':'8035550333'},
                          sender_phone_home='8035550222',sender_phone_cell='8035550333',cash_received='20')
        cid = self.profile()['customer_id']
        for legacy in (False, True):
            if legacy:
                with closing(self.main.get_rw()) as db, db:
                    for table, columns in {'customers':('phone_home','phone_cell'), 'orders':('sender_phone_home','sender_phone_cell'),
                        'payments':cash_tender.FIELDS,'proposal_payments':cash_tender.FIELDS}.items():
                        for column in columns:
                            db.execute(f'ALTER TABLE {table} DROP COLUMN {column}')
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                destination = root / 'records.zip'
                with closing(self.main.get_db()) as db:
                    backup_restore.create(db,destination,['records'],root,root,root,root/'missing.css')
                archive_bytes = BytesIO(destination.read_bytes())
            with ZipFile(archive_bytes) as archive:
                manifest = backup_restore.read_manifest(archive)
                with closing(self.main.get_rw()) as db, db:
                    db_schema.initialize(db)
                    backup_restore.restore(db,archive,manifest,['records'],self.main.audit,'test restore')
            with closing(self.main.get_db()) as db:
                customer = db.execute('SELECT * FROM customers WHERE customer_id=?',(cid,)).fetchone()
                payment = db.execute('SELECT * FROM payments WHERE entity_id=?',(saved['entity_id'],)).fetchone()
                self.assertEqual(customer['phone_home'],None if legacy else '8035550222')
                self.assertEqual(payment['cash_change_cents'],None if legacy else 930)
                self.assertEqual(payment['amount'],10.7)

    def test_cash_retries_before_upgrade_remain_valid_without_inventing_evidence(self):
        pid = self.pos.post(self.owner,'/api/proposals',{'type':'event','title':'Legacy retry','new_customer':{'name':'Legacy Buyer'}})['entity_id']
        body = {'method':'cash','amount':'25','request_id':uuid4().hex}
        endpoint = f'/api/proposal/{pid}/payments'
        result = self.pos.post(self.owner,endpoint,body)
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE proposal_payments SET cash_received_cents=NULL,cash_tender_cents=NULL,cash_change_cents=NULL WHERE id=?',(result['id'],))
        replay = self.pos.post(self.owner,endpoint,body)
        self.assertEqual(replay['id'],result['id'])
        self.assertNotIn('cash_received_cents',replay)
        self.pos.post(self.owner,endpoint,{**body,'cash_received':'40'},409)


if __name__ == '__main__':
    unittest.main()
