"""Check references stay with their payments, receipts, histories and retries."""
from contextlib import closing
import unittest

import test_locations
from app import payment_types, receipt_printing, location_api


class CheckReferenceTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.pos.post(self.owner, '/api/staff/register', {'register_id': 1})

    def order(self, **extra):
        return self.pos.post(self.owner, '/api/orders', {
            'payment_method': 'cash', 'items': [{'name': 'Flowers', 'price': '10'}],
            'delivery_charge': '0', 'new_customer': {'name': 'Check Buyer'}, **extra})['entity_id']

    def test_checkout_preserves_leading_zeros_in_history_receipts_and_reports(self):
        eid = self.order(payment_method='check', check_number=' 001234 ',
                         payment={'method': 'check', 'amount': '10.70'})
        order = self.pos.get(self.owner, f'/api/order/{eid}')
        self.assertEqual(order['payments'][0]['check_number'], '001234')
        self.assertEqual(order['check_number'], '001234')
        self.assertIn('Check # 001234', self.owner.get(f'/print/{eid}/receipt').text)
        settings = {'receipt_mode': 'network', 'receipt_address': '192.168.1.20'}
        output = receipt_printing.format_receipt(receipt_printing.configuration(settings), settings, order)
        self.assertIn(b'Check # 001234', output)
        ledger = self.owner.get(f"/print/accounts/customer:{order['customer_id']}/document?kind=ledger")
        self.assertEqual(ledger.status_code, 200)
        self.assertIn('Check # 001234', ledger.text)
        day = order['financial']['business_date']
        report = self.pos.get(self.owner, f'/api/reports/payment-types?period=custom&from={day}&to={day}')
        self.assertEqual(next(row['check_number'] for row in report['rows'] if row['reference'] == order['increment_id']), '001234')

    def test_account_allocation_keeps_one_check_reference_and_rejects_changed_retry(self):
        eid = self.order(payment_method='house_account', charge_to_house_account=True)
        order = self.pos.get(self.owner, f'/api/order/{eid}')
        other = self.order(payment_method='house_account', charge_to_house_account=True,
                           customer_id=order['customer_id'], new_customer=None)
        endpoint = f"/api/collections/accounts/{order['customer_id']}"
        payment = {'method': 'check', 'amount': '15', 'check_number': '000056'}
        quote = self.pos.post(self.owner, endpoint + '/quote', payment)
        changed = self.pos.post(self.owner, endpoint + '/quote', {**payment, 'check_number': '000057'})
        self.assertNotEqual(quote['quote_hash'], changed['quote_hash'])
        body = {**payment, 'quote_hash': quote['quote_hash'], 'request_key': 'check-account-payment-0001'}
        result = self.pos.post(self.owner, endpoint, body)
        self.assertTrue(self.pos.post(self.owner, endpoint, body)['replayed'])
        self.pos.post(self.owner, endpoint, {**body, 'check_number': '000057'}, 409)
        with closing(self.main.get_db()) as db:
            refs = [tuple(row) for row in db.execute('SELECT c.check_number,p.check_number FROM invoice_collections c JOIN payments p ON p.id=c.payment_id')]
            self.assertEqual(refs, [('000056', '000056'), ('000056', '000056')])
            row = db.execute('SELECT c.*,o.increment_id,a.response FROM invoice_collections c JOIN orders o USING(entity_id) LEFT JOIN account_collection_requests a ON a.request_key=c.account_request_key WHERE c.id=?', (result['collection_id'],)).fetchone()
            receipt_order = location_api.collection_receipt_order(db, row)
            self.assertEqual(receipt_order['check_number'], '000056')
            self.assertIn('Check # 000056', receipt_printing.browser_receipt({}, order=receipt_order))
        account = self.pos.get(self.owner, f"/api/customer-account?key=customer:{order['customer_id']}")
        self.assertEqual({row['check_number'] for row in account['collections']['rows']}, {'000056'})

    def test_single_invoice_check_reference_survives_payment_and_idempotent_retry(self):
        eid = self.order(payment_method='house_account', charge_to_house_account=True)
        body = {'method': 'check', 'amount': '5', 'check_number': 'CHK-003', 'request_key': 'check-invoice-payment-0001'}
        self.pos.post(self.owner, f'/api/collections/{eid}', body)
        self.assertTrue(self.pos.post(self.owner, f'/api/collections/{eid}', body)['replayed'])
        self.pos.post(self.owner, f'/api/collections/{eid}', {**body, 'check_number': 'CHK-004'}, 409)
        rows = self.pos.get(self.owner, f'/api/order/{eid}')['payments']
        self.assertEqual(rows[0]['check_number'], 'CHK-003')

    def test_mark_paid_and_proposal_payments_store_check_numbers(self):
        eid = self.order()
        preview = self.pos.get(self.owner, f'/api/order/{eid}/payment-type')
        self.pos.post(self.owner, f'/api/order/{eid}/payment-type', {'method': 'check', 'mark_paid': True,
            'check_number': '0018', 'digest': preview['digest'], 'reason': 'Received check'})
        self.assertEqual(self.pos.get(self.owner, f'/api/order/{eid}')['payments'][0]['check_number'], '0018')
        pid = self.pos.post(self.owner, '/api/proposals', {'type': 'event', 'title': 'Flowers',
            'new_customer': {'name': 'Proposal Buyer'}})['entity_id']
        body = {'amount': '20', 'method': 'check', 'check_number': '0099', 'request_id': 'proposal-check-reference'}
        endpoint = f'/api/proposal/{pid}/payments'
        self.pos.post(self.owner, endpoint, body)
        self.pos.post(self.owner, endpoint, body)
        self.pos.post(self.owner, endpoint, {**body, 'check_number': '0100'}, 409)
        self.assertEqual(self.pos.get(self.owner, endpoint)['rows'][0]['check_number'], '0099')

    def test_invalid_references_are_rejected_and_noncheck_values_are_ignored(self):
        for value in (42, {}, 'x' * 41, '123\n456', '123\x1bp'):
            with self.assertRaises(ValueError):
                payment_types.check_number(value, 'check')
        self.assertIsNone(payment_types.check_number('0012', 'cash'))
        self.assertIsNone(payment_types.check_number(None, 'check'))
        self.order(payment_method='cash', check_number='stale input', payment={'method': 'cash', 'amount': '10.70'})
        self.pos.post(self.owner, '/api/orders', {'payment_method': 'check', 'check_number': 'x' * 41,
            'items': [{'name': 'Flowers', 'price': '10'}], 'delivery_charge': '0'}, 400)
        with closing(self.main.get_rw()) as db, db:
            self.main.db_schema.initialize(db)
            self.main.db_schema.initialize(db)
            self.assertIn('check_number', {row[1] for row in db.execute('PRAGMA table_info(payments)')})

    def test_new_check_for_remaining_balance_preserves_the_original_check(self):
        eid = self.order(payment_method='check', check_number='000101',
                         payment={'method': 'check', 'amount': '5'})
        endpoint = f'/api/order/{eid}/payment-type'
        preview = self.pos.get(self.owner, endpoint)
        self.pos.post(self.owner, endpoint, {'method': 'check', 'check_number': '000102',
            'mark_paid': True, 'digest': preview['digest'], 'reason': 'Second check for balance'})
        order = self.pos.get(self.owner, f'/api/order/{eid}')
        self.assertEqual([row['check_number'] for row in order['payments']], ['000101', '000102'])
        receipt = self.owner.get(f'/print/{eid}/receipt').text
        self.assertIn('000101', receipt)
        self.assertIn('000102', receipt)
