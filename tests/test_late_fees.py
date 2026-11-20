"""Configured charges, non-compounding assessment, removal and statement notices."""
from contextlib import closing, nullcontext
from copy import deepcopy
from datetime import date
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from pypdf import PdfReader
import test_locations
from app import late_fees, receivables, customer_accounts, financials


class LateFeeTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.enterContext(patch.object(late_fees, 'today', return_value=date(2026, 11, 20)))
        self.pos.post(self.owner, '/api/staff/register', {'register_id': 1})
        result = self.pos.post(self.owner, '/api/orders', {'payment_method': 'house_account', 'charge_to_house_account': True,
            'new_customer': {'name': 'Late Fee Buyer', 'email': 'buyer@example.test', 'street': '12 Buyer Lane'},
            'items': [{'name': 'Roses', 'qty': 2, 'price': '10'}], 'delivery_charge': 0})
        self.eid = result['entity_id']
        self.cid = self.pos.get(self.owner, f'/api/order/{self.eid}')['customer_id']
        self.key = f'customer:{self.cid}'
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET created_at='2026-09-01T14:00:00+00:00',house_account_due_date='2026-10-01' WHERE entity_id=?", (self.eid,))
        self.rules = {'enabled': True, 'kind': 'fixed', 'value': '5.00', 'days_overdue': 7, 'repeat_days': 0, 'taxable': False}
        self.route = '/api/accounting/late-fees'

    def enable(self, **extra):
        return self.pos.post(self.owner, self.route + '/policy', {**self.rules, **extra})

    def listing(self, suffix=''):
        return self.pos.get(self.owner, self.route + suffix)

    def account(self):
        return self.pos.get(self.owner, '/api/customer-account?key=' + self.key)

    def test_disabled_by_default_and_fixed_fee_is_a_collectible_separate_house_charge(self):
        self.assertFalse(self.listing()['policy']['enabled'])
        self.assertEqual(late_fees.assess(self.main, force=True), 0)
        self.assertEqual(self.enable()['assessed'], 1)
        fee = self.listing()['rows'][0]
        self.assertEqual((fee['amount_cents'], fee['remaining_cents']), (500, 500))
        fee_detail = self.pos.get(self.owner, f"/api/order/{fee['fee_invoice_id']}")
        self.assertEqual(fee_detail['financial']['record_type'], 'Late-Fee')
        self.assertEqual(fee_detail['financial']['due'], 5)
        history = {row['entity_id']: row for row in self.account()['history']['rows']}
        self.assertEqual(history[fee['fee_invoice_id']]['record_type'], 'Late-Fee')
        self.assertEqual(history[self.eid]['record_type'], 'Invoice')
        ledger = self.owner.get(f'/print/accounts/{self.key}/document?kind=ledger')
        self.assertEqual(ledger.status_code, 200)
        self.assertIn('<strong>Late-Fee</strong>', ledger.text)
        self.assertEqual((self.account()['house_account']['open_balance'], self.account()['house_account']['late_fees']), (26.4, 5))
        self.assertNotIn(fee['fee_invoice_id'], [row['entity_id'] for row in self.pos.get(self.owner, '/api/orders')['rows']])
        self.assertEqual(self.pos.get(self.owner, f'/api/order/{self.eid}')['grand_total'], 21.4)
        statement = self.owner.get(f'/print/accounts/{self.key}/receivables').text
        self.assertIn('Late fee for invoice', statement)
        self.assertIn('x 1', statement)
        self.assertIn('$26.40', statement)
        invoices = self.pos.get(self.owner, f'/api/collections/accounts/{self.cid}')
        self.assertEqual(invoices['payable_balance'], 26.4)
        self.assertEqual(late_fees.assess(self.main, force=True), 0)
        self.pos.post(self.owner, f"/api/collections/{fee['fee_invoice_id']}", {'method': 'cash', 'amount': '5', 'request_key': 'late-fee-payment-key-0001'})
        self.assertEqual(self.listing()['outstanding_count'], 0)
        self.assertEqual(self.account()['house_account']['open_balance'], 21.4)
        self.assertEqual(self.pos.get(self.owner, f"/api/order/{fee['fee_invoice_id']}")['financial']['record_type'], 'Late-Fee')

    def test_late_fee_display_type_preserves_other_record_classifications(self):
        for kind in ('Cancelled', 'Credit', 'Draft', 'Voided', 'Review void', 'Missing invoice total'):
            self.assertEqual(financials.record_type({'kind': kind, 'order_type': late_fees.TYPE}), kind)
        self.assertEqual(financials.record_type({'kind': 'Invoice', 'order_type': 'Delivery'}), 'Invoice')
        self.assertEqual(financials.record_type({'kind': 'Invoice', 'order_type': ' house account / late fee '}), 'Late-Fee')

    def test_grace_period_and_percentage_use_remaining_principal_after_partial_payment(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET house_account_due_date='2026-11-14' WHERE entity_id=?", (self.eid,))
        self.pos.post(self.owner, f'/api/collections/{self.eid}', {'method': 'cash', 'amount': '5', 'request_key': 'late-fee-partial-payment-0001'})
        self.assertEqual(self.enable(kind='percentage', value='10')['assessed'], 0)
        self.assertEqual(late_fees.assess(self.main, as_of=date(2026, 11, 21), force=True), 1)
        self.assertEqual(self.listing()['rows'][0]['amount_cents'], 164)
        self.assertEqual(self.account()['house_account']['open_balance'], 18.04)

    def test_remove_one_keeps_payment_and_does_not_reassess_same_cycle_or_compound(self):
        self.enable(repeat_days=30)
        fee = self.listing()['rows'][0]
        self.pos.post(self.owner, f"/api/collections/{fee['fee_invoice_id']}", {'method': 'cash', 'amount': '2', 'request_key': 'late-fee-partial-fee-0001'})
        result = self.pos.post(self.owner, self.route + '/remove', {'ids': [fee['id']], 'reason': 'Courtesy waiver'})
        self.assertEqual(result, {'removed': 1, 'amount': 3})
        self.assertEqual(self.account()['house_account']['open_balance'], 21.4)
        self.assertEqual(late_fees.assess(self.main, force=True), 0)
        self.assertEqual(late_fees.assess(self.main, as_of=date(2026, 12, 19), force=True), 0)
        self.assertEqual(late_fees.assess(self.main, as_of=date(2026, 12, 20), force=True), 1)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT sum(cents) FROM invoice_collections WHERE entity_id=?', (fee['fee_invoice_id'],)).fetchone()[0], 200)
            self.assertEqual(db.execute("SELECT sum(cents) FROM invoice_adjustments WHERE kind='write_off' AND entity_id=?", (fee['fee_invoice_id'],)).fetchone()[0], 300)
            parents = {row[0] for row in db.execute('SELECT parent_entity_id FROM late_fee_assessments')}
            self.assertEqual(parents, {self.eid})
        common = self.pos.get(self.owner, f'/api/customers/{self.cid}/commonly-ordered')['rows']
        self.assertFalse(any('Late fee' in row['name'] for row in common))

    def test_remove_all_includes_imported_fees_and_preserves_imported_source_and_other_accounts(self):
        second = self.pos.post(self.owner, '/api/orders', {'payment_method': 'house_account', 'charge_to_house_account': True,
            'new_customer': {'name': 'Other Buyer'}, 'items': [{'name': 'Flowers', 'price': '10'}], 'delivery_charge': 0})['entity_id']
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET house_account_due_date='2026-10-01' WHERE entity_id=?", (second,))
            receivables.save_late_fee_snapshot(db, '2026-11-01', {(self.key, '2026-10-31'): 250})
        self.enable()
        self.assertEqual(self.listing()['outstanding_count'], 3)
        result = self.pos.post(self.owner, self.route + '/remove', {'all_outstanding': True, 'account_key': self.key, 'digest': self.listing('?account_key=' + self.key)['digest'], 'reason': 'Forgive all account fees'})
        self.assertEqual(result, {'removed': 2, 'amount': 7.5})
        self.assertEqual(self.listing()['outstanding_count'], 1)
        self.assertEqual(self.account()['house_account']['late_fees'], 0)
        with closing(self.main.get_rw()) as db, db:
            self.assertEqual(db.execute('SELECT remaining_cents FROM imported_late_fees').fetchone()[0], 250)
            self.main.db_schema.initialize(db)
        self.assertEqual(self.account()['house_account']['late_fees'], 0)
        self.pos.post(self.owner, self.route + '/remove', {'all_outstanding': True, 'digest': self.listing()['digest'], 'reason': 'Global fee waiver'})
        self.assertEqual(self.listing()['outstanding_count'], 0)

    def test_account_credits_prevent_charging_covered_overdue_principal(self):
        credit = self.pos.post(self.owner, '/api/orders', {'customer_id': self.cid, 'payment_method': 'house_account', 'charge_to_house_account': True,
            'items': [{'name': 'Corrected order', 'price': '1'}], 'delivery_charge': 0})['entity_id']
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO order_edit_balances(entity_id,balance_cents,updated_at) VALUES(?,-2140,'2026-11-20')", (credit,))
        self.assertEqual(self.enable()['assessed'], 0)
        self.assertEqual(self.listing()['outstanding_count'], 0)

    def test_invalid_rules_roles_and_removal_requests_are_rejected_without_changing_balances(self):
        for extra in ({'value': '-1'}, {'value': 'NaN'}, {'kind': 'percentage', 'value': '101'}, {'days_overdue': 0}, {'repeat_days': -1}, {'enabled': 1}):
            self.pos.post(self.owner, self.route + '/policy', {**self.rules, **extra}, 400)
        self.assertFalse(self.listing()['policy']['enabled'])
        cashier, _, _ = self.pos.add_staff('late-fee-cashier', [(1, 'sales')])
        self.pos.get(cashier, self.route, 403)
        self.pos.post(cashier, self.route + '/policy', self.rules, 403)
        self.pos.post(cashier, self.route + '/assess', {}, 403)
        self.pos.post(cashier, self.route + '/remove', {'all_outstanding': True, 'reason': 'No permission'}, 403)
        self.assertEqual(self.pos.client().get(self.route).status_code, 303)
        self.enable()
        self.pos.post(self.owner, self.route + '/remove', {'all_outstanding': True, 'reason': ''}, 400)
        self.pos.post(self.owner, self.route + '/remove', {'ids': ['native:999999'], 'reason': 'Stale selection'}, 400)
        self.assertEqual(self.listing()['outstanding_amount'], 5)
        self.pos.post(self.owner, self.route + '/policy', {**self.rules, 'enabled': False})
        self.assertEqual(late_fees.assess(self.main, as_of=date(2027, 1, 1), force=True), 0)
        bookkeeper, _, _ = self.pos.add_staff('late-fee-bookkeeper', [(1, 'bookkeeper')], company='bookkeeper')
        fees = self.pos.get(bookkeeper, self.route)
        self.pos.post(bookkeeper, self.route + '/policy', self.rules, 403)
        self.pos.post(bookkeeper, self.route + '/remove', {'ids': [fees['rows'][0]['id']], 'reason': 'Bookkeeper courtesy waiver'})
        self.assertEqual(self.listing()['outstanding_count'], 0)
        self.assertEqual(self.listing('?history=1')['rows'][0]['status'], 'Removed')


    def test_late_fee_notice_uses_reviewed_recipient_and_contains_updated_statement_html_and_pdf(self):
        self.enable()
        self.pos.post(self.owner, '/api/settings', {'smtp_enabled': '1', 'smtp_host': 'smtp.example.test', 'smtp_from_address': 'shop@example.test'})
        scope = {'account_keys': [self.key], 'notice': 'late_fee'}
        preview = self.pos.post(self.owner, '/api/receivables/email/preview', scope)
        self.assertEqual(preview['rows'][0]['account_email'], 'buyer@example.test')
        self.assertEqual(preview['rows'][0]['late_fees'], 5)
        self.assertEqual(preview['rows'][0]['open_balance'], 26.4)
        changed = {**scope, 'recipient_email': 'billing@example.test'}
        preview = self.pos.post(self.owner, '/api/receivables/email/preview', changed)
        relay = Mock()
        with patch.object(self.main.smtp_relay, 'connected', return_value=nullcontext(relay)):
            result = self.pos.post(self.owner, '/api/receivables/email/send', {**changed, 'digest': preview['digest'], 'request_key': 'e' * 32})
        self.assertEqual(result['sent'], [self.key])
        message = relay.send_message.call_args.args[0]
        self.assertEqual(str(message['To']), 'billing@example.test')
        self.assertIn('late-fee notice', str(message['Subject']))
        html = message.get_body(preferencelist=('html',)).get_content()
        self.assertIn('Late-fee notice', html)
        self.assertIn('$5.00', html)
        self.assertIn('$26.40', html)
        self.assertIn('Late fee for invoice', html)
        self.assertNotIn('no Message Content', html)
        self.assertIn('late-fee notice', message.get_body(preferencelist=('plain',)).get_content().casefold())
        attachment, = list(message.iter_attachments())
        self.assertEqual(attachment.get_content_type(), 'application/pdf')
        pdf = PdfReader(BytesIO(attachment.get_payload(decode=True)))
        text = '\n'.join(page.extract_text() for page in pdf.pages)
        self.assertIn('late-fee notice', text.casefold())
        self.assertIn('$26.40', text)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT email FROM customers WHERE customer_id=?', (self.cid,)).fetchone()[0], 'buyer@example.test')

    def test_removed_fees_invalidate_a_prepared_notice_and_cannot_be_emailed_as_due(self):
        self.enable()
        self.pos.post(self.owner, '/api/settings', {'smtp_enabled': '1', 'smtp_host': 'smtp.example.test', 'smtp_from_address': 'shop@example.test'})
        scope = {'account_keys': [self.key], 'notice': 'late_fee'}
        preview = self.pos.post(self.owner, '/api/receivables/email/preview', scope)
        self.pos.post(self.owner, self.route + '/remove', {'all_outstanding': True, 'digest': self.listing()['digest'], 'reason': 'Remove before sending'})
        with patch.object(self.main.smtp_relay, 'connected') as relay:
            self.pos.post(self.owner, '/api/receivables/email/send', {**scope, 'digest': preview['digest'], 'request_key': 'f' * 32}, 409)
            relay.assert_not_called()
        self.assertEqual(self.pos.post(self.owner, '/api/receivables/email/preview', scope)['rows'], [])

    def test_unknown_imported_and_nonhouse_balances_are_not_assessed(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET source='archive' WHERE entity_id=?", (self.eid,))
        self.assertEqual(self.enable()['assessed'], 0)
        self.assertEqual(self.listing()['outstanding_count'], 0)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET source='clone',house_account_due_date=NULL,channel_suffix=NULL,payment_method='cash',payment_method_print='Cash' WHERE entity_id=?", (self.eid,))
        self.assertEqual(late_fees.assess(self.main, force=True), 0)

    def test_backup_restores_policy_assessments_and_waivers_without_reassessing_removed_fee(self):
        self.enable()
        fee = self.listing()['rows'][0]
        self.pos.post(self.owner, self.route + '/remove', {'ids': [fee['id']], 'reason': 'Backup waiver history'})
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path('src/schema_reference.sql').read_text())
        backup = self.owner.get('/api/admin/backup/download?category=records&category=settings')
        self.assertEqual(backup.status_code, 200)
        headers = {'Content-Type': 'application/zip'}
        preview = self.owner.post('/api/admin/backup/preview', content=backup.content, headers=headers)
        self.assertEqual(preview.status_code, 200, preview.text)
        response = self.owner.post('/api/admin/backup/restore?category=records&category=settings', content=backup.content,
            headers={**headers, 'X-POS-Restore': 'replace', 'X-POS-Backup-Digest': preview.json()['digest']})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.owner.post('/login', data={'username': 'admin', 'password': 'owner password long'}).status_code, 303)
        self.assertTrue(self.listing()['policy']['enabled'])
        self.assertEqual(self.listing()['outstanding_count'], 0)
        self.assertEqual(late_fees.assess(self.main, force=True), 0)
        self.assertEqual(self.account()['house_account']['open_balance'], 21.4)

    def test_optional_late_fee_tax_uses_the_selling_locations_rate(self):
        self.assertEqual(self.enable(taxable=True)['assessed'], 1)
        row = self.listing()['rows'][0]
        self.assertEqual(row['remaining_cents'], 535)
        fee = self.pos.get(self.owner, f"/api/order/{row['fee_invoice_id']}")
        self.assertEqual((fee['subtotal'], fee['tax'], fee['grand_total']), (5, .35, 5.35))
        self.assertEqual(self.account()['house_account']['open_balance'], 26.75)

    def test_bulk_removal_requires_a_current_review_of_the_fee_scope(self):
        self.enable()
        original = self.listing()
        fee = original['rows'][0]
        self.pos.post(self.owner, f"/api/collections/{fee['fee_invoice_id']}", {'method': 'cash', 'amount': '1', 'request_key': 'fee-race-payment-0001'})
        self.pos.post(self.owner, self.route + '/remove', {'all_outstanding': True, 'digest': original['digest'], 'reason': 'Outdated review'}, 400)
        self.assertEqual(self.listing()['outstanding_amount'], 4)
        current = self.listing()
        result = self.pos.post(self.owner, self.route + '/remove', {'all_outstanding': True, 'digest': current['digest'], 'reason': 'Updated review'})
        self.assertEqual(result['amount'], 4)

    def test_late_fee_follows_an_explicit_correction_to_the_original_guest_buyer(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET customer_id=NULL,guest_email_key='buyer@example.test' WHERE entity_id=?", (self.eid,))
            db.execute("INSERT INTO customers(customer_id,name,email) VALUES(100,'Correct Buyer','correct@example.test')")
        self.enable()
        with closing(self.main.get_rw()) as db, db:
            customer_accounts.link_order(db, self.eid, 100)
        self.assertEqual(self.account()['house_account']['open_balance'], 0)
        corrected = self.pos.get(self.owner, '/api/customer-account?key=customer:100')
        self.assertEqual(corrected['house_account']['open_balance'], 26.4)
        self.assertEqual(self.listing('?account_key=customer:100')['outstanding_count'], 1)
