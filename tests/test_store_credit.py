"""Overpayments require exact consent and remain customer liabilities, not sales."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

import test_locations
from app import receipt_printing, store_credit, customer_accounts, backup_restore


class StoreCreditTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.pos.post(self.owner, '/api/staff/register', {'register_id': 1})

    def checkout(self, **extra):
        return {'payment_method':'cash','items':[{'name':'Flowers','price':'10'}], 'delivery_charge':'0',
            'new_customer':{'name':'Credit Buyer'}, 'payment':{'method':'cash','amount':'50'}, **extra}

    def issue(self, **extra):
        body = self.checkout(**extra)
        quote = self.pos.post(self.owner, '/api/orders/quote', body)
        self.assertEqual(quote['store_credit_cents'], 3930)
        approved = {**body,'allow_store_credit':True,'store_credit_cents':3930,'request_key':'overpay-checkout-key-0001'}
        result = self.pos.post(self.owner, '/api/orders', approved)
        return result, approved

    def account(self, cid):
        return self.pos.get(self.owner, f'/api/customer-account?key=customer:{cid}')

    def house_order(self, cid):
        return self.pos.post(self.owner, '/api/orders', self.checkout(customer_id=cid,new_customer=None,
            payment_method='house_account',charge_to_house_account=True,payment=None))['entity_id']

    def test_checkout_warns_requires_exact_consent_and_preserves_amounts_receipts_and_retry(self):
        body = self.checkout()
        quote = self.pos.post(self.owner, '/api/orders/quote', body)
        self.assertEqual(quote['store_credit_cents'],3930)
        self.pos.post(self.owner,'/api/orders',body,400)
        self.pos.post(self.owner,'/api/orders',{**body,'allow_store_credit':True,'store_credit_cents':3900},400)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM store_credit_entries').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM customers').fetchone()[0],0)
        result, approved = self.issue()
        self.assertEqual(self.pos.post(self.owner,'/api/orders',approved)['entity_id'],result['entity_id'])
        eid = result['entity_id']
        order = self.pos.get(self.owner,f'/api/order/{eid}')
        self.assertEqual((order['financial']['invoice_total'],order['financial']['paid'],order['store_credit_issued']), (10.7,10.7,39.3))
        self.assertEqual(order['financial']['flags'],[])
        self.assertEqual(self.account(order['customer_id'])['store_credit_balance'],39.3)
        receipt = self.owner.get(f'/print/{eid}/receipt').text
        self.assertIn('Store credit issued $39.30',receipt)
        self.assertIn('Total received $50.00',receipt)
        printer = receipt_printing.configuration({'receipt_mode':'network','receipt_address':'192.168.1.20'})
        self.assertIn(b'Store credit issued',receipt_printing.format_receipt(printer,{},order))
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM store_credit_entries').fetchone()[0],1)

    def test_account_overpayment_and_future_credit_payment_do_not_duplicate_cash_receipts(self):
        result, _ = self.issue()
        original = self.pos.get(self.owner,f"/api/order/{result['entity_id']}")
        cid = original['customer_id']
        eid = self.house_order(cid)
        endpoint = f'/api/collections/accounts/{cid}'
        self.assertEqual(self.pos.get(self.owner,endpoint)['store_credit_balance'],39.3)
        payment = {'method':'check','check_number':'00053','amount':'20'}
        quote = self.pos.post(self.owner,endpoint+'/quote',payment)
        self.assertEqual((quote['applied_cents'],quote['store_credit_cents']),(1070,930))
        payload = {**payment,'quote_hash':quote['quote_hash'],'request_key':'overpay-account-key-0001'}
        self.pos.post(self.owner,endpoint,payload,400)
        paid = self.pos.post(self.owner,endpoint,{**payload,'allow_store_credit':True,'store_credit_cents':930})
        self.assertEqual(paid['balance_cents'],0)
        self.assertTrue(self.pos.post(self.owner,endpoint,{**payload,'allow_store_credit':True,'store_credit_cents':930})['replayed'])
        self.assertEqual(self.account(cid)['store_credit_balance'],48.6)
        future = self.house_order(cid)
        credit = {'method':'store_credit','amount':'10.70'}
        quote = self.pos.post(self.owner,endpoint+'/quote',credit)
        response = self.pos.post(self.owner,endpoint,{**credit,'quote_hash':quote['quote_hash'],'request_key':'redeem-credit-key-0001'})
        self.assertEqual(response['balance_cents'],0)
        self.assertEqual(self.account(cid)['store_credit_balance'],37.9)
        day = original['financial']['business_date']
        closeout = self.pos.get(self.owner,f'/api/collections?from={day}&to={day}')
        self.assertEqual(closeout['total_amount'],70)
        report = self.pos.get(self.owner,f'/api/reports/payment-types?period=custom&from={day}&to={day}')
        self.assertEqual(sum(row['net_received'] for row in report['summary']),70)
        self.assertEqual(next(row['store_credit_used'] for row in report['summary'] if row['code']=='store_credit'),10.7)
        refund = {'kind':'refund','collection_id':response['collection_id'],'amount':'5',
                  'reason':'Returned credit-funded purchase','request_key':'restore-store-credit-key-0001'}
        self.pos.post(self.owner,f'/api/collections/{future}/adjustments',refund)
        self.pos.post(self.owner,f'/api/collections/{future}/adjustments',refund)
        self.assertEqual(self.account(cid)['store_credit_balance'],42.9)
        self.assertEqual(self.pos.get(self.owner,f'/api/collections?from={day}&to={day}')['total_amount'],70)

    def test_single_invoice_decline_and_exact_retry_and_insufficient_credit(self):
        base = self.pos.post(self.owner,'/api/orders',self.checkout(payment_method='house_account',charge_to_house_account=True,payment=None))
        eid = base['entity_id']
        payment = {'method':'check','check_number':'00111','amount':'12','request_key':'single-overpay-key-0001'}
        self.pos.post(self.owner,f'/api/collections/{eid}',payment,409)
        approved = {**payment,'allow_store_credit':True,'store_credit_cents':130}
        self.pos.post(self.owner,f'/api/collections/{eid}',approved)
        self.assertTrue(self.pos.post(self.owner,f'/api/collections/{eid}',approved)['replayed'])
        self.pos.post(self.owner,f'/api/collections/{eid}',{**approved,'store_credit_cents':129},400)
        cid = self.pos.get(self.owner,f'/api/order/{eid}')['customer_id']
        future = self.house_order(cid)
        self.pos.post(self.owner,f'/api/collections/{future}',{'method':'store_credit','amount':'2','request_key':'credit-insufficient-key-0001'},400)
        self.assertEqual(self.account(cid)['store_credit_balance'],1.3)

    def test_card_overpayment_keeps_fee_quote_and_invoice_sale_separate_from_credit(self):
        self.pos.post(self.owner,'/api/settings',{'credit_card_fee_enabled':'1','credit_card_fee_rate':'3'})
        body = self.checkout(payment_method='credit_card',payment={'method':'credit_card','amount':'50'})
        quote = self.pos.post(self.owner,'/api/orders/quote',body)
        self.assertEqual(quote['store_credit_cents'],3930)
        self.assertGreater(quote['credit_card_fee'],0)
        result = self.pos.post(self.owner,'/api/orders',{**body,'allow_store_credit':True,'store_credit_cents':3930,
            'expected_total':quote['grand_total'],'expected_payment_total':quote['payment_total']})
        detail = self.pos.get(self.owner,f"/api/order/{result['entity_id']}")
        self.assertEqual(detail['financial']['invoice_total'],quote['grand_total'])
        self.assertAlmostEqual(detail['financial']['paid']+detail['store_credit_issued'],quote['payment_total'])

    def test_credit_is_private_follows_merged_profiles_and_appears_on_ledger_and_statement(self):
        result, _ = self.issue()
        cid = self.pos.get(self.owner,f"/api/order/{result['entity_id']}")['customer_id']
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO customers(customer_id,name) VALUES(900,'Merged Buyer')")
            customer_accounts.merge(db,900,cid)
        self.assertEqual(self.account(900)['store_credit_balance'],39.3)
        eid = self.house_order(900)
        ledger = self.owner.get('/print/accounts/customer:900/document?kind=ledger')
        statement = self.owner.get('/print/accounts/customer:900/receivables')
        self.assertEqual(ledger.status_code,200)
        self.assertIn('Store credit issued',ledger.text)
        self.assertIn('Store credit available: $39.30',ledger.text)
        self.assertIn('Store credit available: $39.30',statement.text)
        other = self.pos.post(self.owner,'/api/orders',self.checkout(new_customer={'name':'Other Buyer'},
            payment_method='house_account',charge_to_house_account=True,payment=None))['entity_id']
        other_cid = self.pos.get(self.owner,f'/api/order/{other}')['customer_id']
        self.pos.post(self.owner,f'/api/collections/accounts/{other_cid}/quote',{'method':'store_credit','amount':'1'},409)
        self.assertEqual(self.account(other_cid)['store_credit_balance'],0)
        sales, _, _ = self.pos.add_staff('credit-counter',[(1,'sales')])
        self.pos.post(sales,f'/api/collections/{eid}',{'method':'store_credit','amount':'1','request_key':'credit-permission-key-0001'},403)

    def test_stale_credit_quote_cannot_spend_a_changed_balance_or_change_the_confirmed_excess(self):
        result, _ = self.issue()
        cid = self.pos.get(self.owner,f"/api/order/{result['entity_id']}")['customer_id']
        first = self.house_order(cid)
        self.house_order(cid)
        endpoint = f'/api/collections/accounts/{cid}'
        payment = {'method':'store_credit','amount':'20'}
        quote = self.pos.post(self.owner,endpoint+'/quote',payment)
        self.pos.post(self.owner,f'/api/collections/{first}',{'method':'store_credit','amount':'5','request_key':'stale-credit-spend-key-0001'})
        self.pos.post(self.owner,endpoint,{**payment,'quote_hash':quote['quote_hash'],'request_key':'stale-credit-quote-key-0001'},409)
        self.assertEqual(self.account(cid)['store_credit_balance'],34.3)
        with self.assertRaises(ValueError):
            store_credit.confirmed({'allow_store_credit':True,'store_credit_cents':500},0)

    def test_proposal_overpayment_requires_consent_and_becomes_separate_customer_credit(self):
        pid = self.pos.post(self.owner,'/api/proposals',{'type':'event','title':'Credit event',
            'new_customer':{'name':'Event Buyer'}})['entity_id']
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE proposals SET grand_total=25,total_paid_amount=0 WHERE entity_id=?',(pid,))
            cid = db.execute('SELECT primary_customer_id FROM proposals WHERE entity_id=?',(pid,)).fetchone()[0]
        body = {'method':'check','check_number':'0055','amount':'30','request_id':'proposal-overpayment-0001'}
        endpoint = f'/api/proposal/{pid}/payments'
        self.pos.post(self.owner,endpoint,body,400)
        approved = {**body,'allow_store_credit':True,'store_credit_cents':500}
        result = self.pos.post(self.owner,endpoint,approved)
        self.pos.post(self.owner,endpoint,approved)
        self.assertEqual(result['total_paid_amount'],25)
        self.assertEqual(self.account(cid)['store_credit_balance'],5)
        self.assertEqual(self.pos.get(self.owner,endpoint)['rows'][0]['store_credit_issued'],5)
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE proposals SET grand_total=25.2 WHERE entity_id=?',(pid,))
        pennies = {**body,'amount':'0.30','request_id':'proposal-credit-pennies-0001',
                   'allow_store_credit':True,'store_credit_cents':10}
        self.pos.post(self.owner,endpoint,pennies)
        self.pos.post(self.owner,endpoint,pennies)
        self.assertEqual(self.account(cid)['store_credit_balance'],5.1)
        self.pos.post(self.owner,'/api/staff/location',{'location_id':None})
        blocked = self.pos.post(self.owner,endpoint,{**approved,'amount':'30','store_credit_cents':3000,
            'request_id':'proposal-credit-without-location'},400)
        self.assertIn('location',blocked['error'])

    def test_store_credit_survives_records_backup_and_restore(self):
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path('src/schema_reference.sql').read_text())
        result, _ = self.issue()
        cid = self.pos.get(self.owner,f"/api/order/{result['entity_id']}")['customer_id']
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            destination = root/'records.zip'
            with closing(self.main.get_db()) as db:
                backup_restore.create(db,destination,['records'],root,root,root,root/'missing.css')
            archive_bytes = BytesIO(destination.read_bytes())
        with ZipFile(archive_bytes) as archive:
            manifest = backup_restore.read_manifest(archive)
            self.assertIn('store_credit_entries',manifest['categories']['records']['tables'])
            with closing(self.main.get_rw()) as db, db:
                db.execute('DELETE FROM store_credit_entries')
            with closing(self.main.get_rw()) as db, db:
                backup_restore.restore(db,archive,manifest,['records'],self.main.audit,'test restore')
                self.assertEqual(store_credit.balance(db,cid),3930)
