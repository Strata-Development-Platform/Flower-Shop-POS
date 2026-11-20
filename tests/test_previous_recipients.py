"""Customer-specific delivery history for the counter, including imported accounts."""
import json
import unittest
from unittest.mock import patch

import test_locations
from app import customer_accounts


class PreviousRecipientsTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        with self.main.get_rw() as db:
            db.executemany('INSERT INTO customers(customer_id,name,email) VALUES(?,?,?)', [
                (1, 'Buyer', 'buyer@example.test'), (2, 'Other Buyer', 'other@example.test'),
                (3, 'Duplicate Buyer', 'old@example.test'), (4, 'Shared One', 'shared@example.test'),
                (5, 'Shared Two', 'shared@example.test')])
        self.route = '/api/customers/1/previous-recipients'

    def order(self, eid, **values):
        row = dict(entity_id=eid, increment_id=str(1000 + eid), customer_id=1, source='archive',
                   created_at='2026-11-18 12:00:00', shipping_name='Recipient',
                   shipping_addr_raw='10 Main St, Example, SC, 29115',
                   recipient_text='Recipient\n10 Main St\nExample, SC 29115\n8035550100',
                   order_type='Phone / Delivery', grand_total=20, selling_location_id=1)
        row.update(values)
        with self.main.get_rw() as db:
            db.execute('INSERT INTO orders (' + ','.join(row) + ') VALUES (' + ','.join('?' for _ in row) + ')', tuple(row.values()))

    def rows(self, client=None, route=None):
        return self.pos.get(client or self.owner, route or self.route)['rows']

    def test_repeated_recipients_keep_latest_contact_and_distinct_addresses(self):
        self.order(10)
        self.order(11, created_at='2026-11-19 12:00:00', recipient_text='Recipient\n10 Main St\nExample, SC 29115\n8035550199', recipient_email='recipient@example.test')
        self.order(12, shipping_addr_raw='20 New St, Example, SC, 29115', recipient_text='Recipient\n20 New St\nExample, SC 29115\n8035550100')
        with patch.object(self.main.CUSTOMER_DIRECTORY, 'account_report', side_effect=AssertionError('No financial ledger needed')):
            rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['phone'], '8035550199')
        self.assertEqual(rows[0]['order_count'], 2)
        self.assertEqual(rows[0]['email'], 'recipient@example.test')
        self.assertEqual(rows[0]['last_order'], '1011')
        self.assertIn('20 New St', rows[1]['address'])
        self.assertNotIn('Recipient', rows[0]['address'])

    def test_effective_account_links_unique_guest_email_and_shared_email_privacy(self):
        self.order(10, customer_id=3)
        self.order(11, customer_id=None, shipping_name='Linked', recipient_text='Linked\n20 Main St\nExample, SC 29115')
        self.order(12, customer_id=None, guest_email_key='buyer@example.test', shipping_name='Guest Recipient', recipient_text='Guest Recipient\n30 Main St\nExample, SC 29115')
        self.order(13, customer_id=None, guest_email_key='shared@example.test')
        self.order(14, customer_id=2, shipping_name='Private', recipient_text='Private\n40 Main St\nExample, SC 29115')
        self.order(15, customer_id=None, guest_email_key='buyer@example.test', shipping_name='Unidentified', recipient_text='Unidentified\n50 Main St\nExample, SC 29115')
        with self.main.get_rw() as db:
            customer_accounts.merge(db, 1, 3)
            customer_accounts.link_order(db, 11, 1)
            db.execute("INSERT INTO audit_log(at,tbl,row_id,field,actor) VALUES('2026-11-19','orders','15',?,'import')", (customer_accounts.MISSING_BUYER_FIELD,))
        self.assertEqual({r['name'] for r in self.rows()}, {'Recipient', 'Linked', 'Guest Recipient'})
        self.assertEqual(self.rows(route='/api/customers/3/previous-recipients'), self.rows())
        self.assertEqual(self.rows(route='/api/customers/4/previous-recipients'), [])
        self.assertEqual([r['name'] for r in self.rows(route='/api/customers/2/previous-recipients')], ['Private'])

    def test_drafts_rejections_cancellations_removals_pickups_and_payments_excluded(self):
        for eid, values in enumerate([{'status': 'Cancelled'}, {'detail_status': 'Rejected'}, {'is_draft': 1},
                                     {'order_type': 'Phone / Pick-Up'}, {'order_type': 'Phone / Taken'},
                                     {'channel_suffix': 'pu-ha'}, {'order_type': 'House Account Payment'},
                                     {}, {}, {'shipping_name': None, 'shipping_addr_raw': None, 'recipient_text': None}], 10):
            self.order(eid, **values)
        with self.main.get_rw() as db:
            db.execute("INSERT INTO fsn_orders(environment,order_id,details,received_at,state,entity_id) VALUES('production','999','{}','2026-11-19','rejected',17)")
            # Use the real removal schema without depending on optional columns.
            fields = {r['name']: r for r in db.execute('PRAGMA table_info(refunded_order_removals)')}
            row = {'entity_id': 18, **{name: 1 if name == 'staff_id' else 'test' for name, field in fields.items() if name != 'entity_id' and field['notnull'] and field['dflt_value'] is None}}
            db.execute('INSERT INTO refunded_order_removals (' + ','.join(row) + ') VALUES (' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        self.assertEqual(self.rows(), [])

    def test_branch_scope_permissions_and_missing_account(self):
        self.order(10)
        self.order(11, selling_location_id=self.pos.branch, shipping_name='West Recipient', recipient_text='West Recipient\n90 West Rd\nExample, SC 29115')
        cashier, _, _ = self.pos.add_staff('recipient-cashier', [(1, 'sales'), (self.pos.branch, 'sales')])
        self.assertEqual([r['name'] for r in self.rows(cashier)], ['Recipient'])
        self.pos.post(cashier, '/api/staff/location', {'location_id': self.pos.branch})
        self.assertEqual([r['name'] for r in self.rows(cashier)], ['West Recipient'])
        clock, _, _ = self.pos.add_staff('recipient-clock', [(1, 'timeclock_only')])
        self.pos.get(clock, self.route, 403)
        self.assertEqual(self.pos.client().get(self.route).status_code, 303)
        self.pos.get(self.owner, '/api/customers/999/previous-recipients', 404)

    def test_captured_imported_contact_preserves_company_unit_and_local_placeholder(self):
        captured = ['Person & Family', 'Example Hospital', '50 Hospital Rd', 'Room 212', 'Example, SC 29115', 'Phone: x']
        self.order(10, shipping_name='Person & Family', recipient_text=None, recipient_lines=json.dumps(captured))
        row = self.rows()[0]
        self.assertEqual(row['phone'], 'x')
        self.assertEqual(row['address'], '\n'.join(captured[1:-1]))
        # A corrected contact block wins over stale imported lines/address summaries.
        with self.main.get_rw() as db:
            db.execute("UPDATE orders SET recipient_text=? WHERE entity_id=10", ('Person & Family\n70 New Rd\nExample, SC 29115\n8035550188',))
        self.assertIn('70 New Rd', self.rows()[0]['address'])
        self.assertNotIn('Hospital', self.rows()[0]['address'])

    def test_history_is_not_silently_truncated_and_refreshes_after_new_orders(self):
        for eid in range(10, 420):
            self.order(eid, shipping_name=f'Recipient {eid}', recipient_text=f'Recipient {eid}\n10 Main St\nExample, SC 29115')
        self.assertEqual(len(self.rows()), 410)
        self.order(420, shipping_name='New Recipient', recipient_text='New Recipient\n10 Main St\nExample, SC 29115')
        self.assertEqual(len(self.rows()), 411)
