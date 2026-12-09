"""Profile corrections preserve customer identity, ledger ownership, and saved history."""
from contextlib import closing
import unittest

import test_locations


class CustomerProfilesTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.pos.post(self.owner, '/api/staff/register', {'register_id': 1})
        self.order = self.pos.post(self.owner, '/api/orders', {
            'new_customer': {'name': 'Profile Buyer', 'email': 'before@example.test', 'street': '10 Old Road'},
            'payment_method': 'house_account', 'charge_to_house_account': True,
            'items': [{'name': 'Flowers', 'price': '30'}], 'delivery_charge': '0'})
        self.cid = self.pos.get(self.owner, '/api/customers/search?q=Profile')[0]['customer_id']
        self.url = f'/api/customer/{self.cid}/profile'

    def profile(self):
        return self.pos.get(self.owner, self.url)

    def save(self, fields, revision=None, status=200, client=None):
        return self.pos.post(client or self.owner, self.url,
            {'expected_revision': revision or self.profile()['record_revision'], 'fields': fields}, status)

    def test_edit_preserves_identity_balances_orders_and_payments_and_refreshes_lookup(self):
        with closing(self.main.get_db()) as db:
            orders = list(map(dict, db.execute('SELECT * FROM orders')))
            payments = list(map(dict, db.execute('SELECT * FROM payments')))
        before = self.pos.get(self.owner, f'/api/customer/{self.cid}')
        original = self.profile()
        saved = self.save({'name': 'Updated Buyer', 'company': 'Updated Company', 'email': 'after@example.test',
            'phone': '8035550100', 'phone_home': '8035550200', 'phone_cell': '8035550300',
            'street': '42 New Lane\nSuite 2', 'city': 'Orangeburg', 'state': 'SC', 'zip': '29115', 'country': 'US',
            'shipping_raw': '25 Delivery Road\nOrangeburg, SC 29115'})['profile']
        self.assertEqual(saved['customer_id'], self.cid)
        self.assertNotEqual(saved['record_revision'], original['record_revision'])
        self.assertIn('42 New Lane', saved['billing_raw'])
        for term in ('Updated', '8035550200', '8035550300', 'before@example.test'):
            self.assertEqual(self.pos.get(self.owner, '/api/customers/search?q=' + term)[0]['customer_id'], self.cid)
        after = self.pos.get(self.owner, f'/api/customer/{self.cid}')
        self.assertEqual({k:v for k,v in after['house_account'].items() if k != 'name'},
                         {k:v for k,v in before['house_account'].items() if k != 'name'})
        self.assertEqual(after['order_count'], before['order_count'])
        with closing(self.main.get_db()) as db:
            self.assertEqual(list(map(dict, db.execute('SELECT * FROM orders'))), orders)
            self.assertEqual(list(map(dict, db.execute('SELECT * FROM payments'))), payments)
            self.assertEqual(db.execute('SELECT count(*) FROM customers').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM customer_contact_versions').fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT raw FROM addresses WHERE owner_kind='customer' AND owner_id=? AND kind='shipping'", (str(self.cid),)).fetchone()[0], saved['shipping_raw'])
            self.assertTrue(db.execute("SELECT 1 FROM audit_log WHERE tbl='customers' AND row_id=? AND field='phone_cell'", (str(self.cid),)).fetchone())
        # Replaying an old edit cannot silently replace a more recent correction.
        self.save({'name': 'Stale'}, original['record_revision'], 409)
        self.assertEqual(self.profile()['name'], 'Updated Buyer')

    def test_inline_attention_keeps_the_street_when_cleared(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE customers SET street=NULL,billing_raw=? WHERE customer_id=?',
                       ('Attn: Purchasing, 12 Main St, Town, VA 23181', self.cid))
        self.assertEqual(self.profile()['attention'], 'Purchasing')
        saved = self.save({'attention':''})['profile']
        self.assertEqual(self.main.customer_address(saved), '12 Main St, Town, VA 23181')

    def test_imported_attention_and_complete_profile_round_trip(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE customers SET billing_raw=? WHERE customer_id=?',
                       ('ATTN: Old department<br>10 Old Road', self.cid))
        original = self.profile()
        self.assertEqual(original['attention'], 'Old department')
        self.assertEqual(original['billing_raw'], '10 Old Road')
        details = dict(grp='Business', since='2012', confirmed='Yes', account_lock='No',
                       gender='Other', fax='555-0199', dob='May 2', vat='EX-12')
        saved = self.save(dict(details, attention='Attn: Accounts Payable',
                               billing_raw='PO Box 7\nTown, VA 23181'))['profile']
        self.assertEqual(saved['attention'], 'Accounts Payable')
        self.assertTrue(saved['billing_custom'])
        self.assertEqual({k:saved[k] for k in details}, details)
        lookup = self.pos.get(self.owner, '/api/customers/search?q=Payable')[0]
        self.assertEqual(lookup['attention'], 'Accounts Payable')
        self.assertEqual(lookup['delivery_address'], '10 Old Road')
        detail = self.pos.get(self.owner, f'/api/customer/{self.cid}')
        self.assertEqual(detail['mailing_address'], 'Attn: Accounts Payable\nPO Box 7\nTown, VA 23181')
        statement = self.owner.get(f'/print/accounts/customer:{self.cid}/receivables')
        self.assertEqual(statement.status_code, 200)
        self.assertIn('Attn: Accounts Payable', statement.text)
        self.assertNotIn('Old department', statement.text)
        self.save({'attention':'', 'billing_raw':'', 'fax':''})
        self.assertEqual(self.profile()['attention'], '')
        self.assertEqual(self.main.customer_address(self.profile()), '10 Old Road')
        self.save({'billing_custom': True}, status=400)
        self.save({'attention':'First\nSecond'}, status=400)

    def test_attention_on_new_and_imported_street_does_not_duplicate_or_reappear(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE customers SET street=? WHERE customer_id=?',
                       ('Attention: Office\n25 Main Street', self.cid))
        self.assertEqual(self.profile()['street'], '25 Main Street')
        self.save({'city':'Richmond', 'state':'VA'})
        self.assertEqual(self.main.customer_address(self.profile()), 'Attn: Office\n25 Main Street\nRichmond, VA')
        self.save({'attention':''})
        self.assertNotIn('Office', self.main.customer_address(self.profile()))
        order = self.pos.post(self.owner, '/api/orders', {
            'new_customer': {'name':'Business Buyer', 'attention':'Office', 'street':'10 Main St'},
            'payment_method':'cash', 'items':[{'name':'Flowers', 'price':20}]})
        ticket = self.pos.get(self.owner, f"/api/order/{order['entity_id']}")
        self.assertEqual(ticket['billing_addr_raw'], 'Attn: Office\n10 Main St')

    def test_clears_optional_contacts_and_does_not_erase_archived_address_on_name_edit(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE customers SET street=NULL,billing_raw=? WHERE customer_id=?', ('Original imported mailing block', self.cid))
        self.save({'name': 'Corrected Name', 'phone_home': '8035550200'})
        self.assertEqual(self.profile()['billing_raw'], 'Original imported mailing block')
        self.save({'phone_home': '', 'shipping_raw': ''})
        self.assertEqual(self.profile()['phone_home'], '')
        with closing(self.main.get_db()) as db:
            count = db.execute('SELECT count(*) FROM customer_contact_versions').fetchone()[0]
        self.save({'name': 'Corrected Name'})
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM customer_contact_versions').fetchone()[0], count)

    def test_invalid_or_financial_fields_never_partially_save(self):
        original = self.profile()
        for fields in ({'name': ''}, {'name': 'New', 'grand_total': 0}, {'customer_id': 5},
                       {'phone_cell': []}, {'street': 'a\0b'}, {'shipping_raw': 'x' * 4001}):
            self.save(fields, status=400)
        self.assertEqual(self.profile(), original)
        self.pos.get(self.owner, '/api/customer/999999/profile', 404)
        self.pos.post(self.owner, '/api/customer/999999/profile', {'expected_revision': 'x', 'fields': {}}, 404)

    def test_permissions_and_merged_profile_staleness_are_enforced(self):
        sales, _, _ = self.pos.add_staff('profile-sales', [(1, 'sales')])
        self.save({'phone': '8035550199'}, client=sales)
        bookkeeper, _, _ = self.pos.add_staff('profile-books', [], company='bookkeeper')
        self.save({'company': 'Books correction'}, client=bookkeeper)
        reader, _, _ = self.pos.add_staff('profile-reader', [(1, 'account_history')])
        driver, _, _ = self.pos.add_staff('profile-driver', [(1, 'driver')])
        for client in (reader, driver):
            self.pos.get(client, self.url, 403)
            self.save({'name': 'Forbidden'}, status=403, client=client)
        previous = self.profile()
        from app import customer_accounts
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO customers(customer_id,name) VALUES(999,'Primary')")
            customer_accounts.merge(db, 999, self.cid)
        self.assertEqual(self.profile()['customer_id'], 999)
        self.save({'name': 'Wrong merged profile'}, previous['record_revision'], 409)

    def test_email_correction_keeps_old_guest_history_and_blocks_unrelated_reassignment(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO orders(entity_id,increment_id,customer_email,grand_total,base_grand_total) VALUES(100,'G100','before@example.test',10,10)")
            db.execute("INSERT INTO orders(entity_id,increment_id,customer_email,grand_total,base_grand_total) VALUES(101,'G101','unrelated@example.test',15,15)")
        before = self.pos.get(self.owner, f'/api/customer/{self.cid}')
        self.save({'email': 'after@example.test'})
        after = self.pos.get(self.owner, f'/api/customer/{self.cid}')
        self.assertEqual(after['order_count'], before['order_count'])
        self.assertEqual({k:v for k,v in after['house_account'].items() if k != 'name'},
                         {k:v for k,v in before['house_account'].items() if k != 'name'})
        revision = self.profile()['record_revision']
        self.save({'email': 'unrelated@example.test', 'name': 'Must roll back'}, status=409)
        self.assertEqual(self.profile()['record_revision'], revision)
        self.assertEqual(self.profile()['name'], 'Profile Buyer')
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM customer_contact_versions').fetchone()[0], 1)
