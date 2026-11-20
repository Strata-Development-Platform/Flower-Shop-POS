"""Reusable customer card text with exact formatting and scoped history."""
from contextlib import closing
import unittest
from unittest.mock import patch

import test_previous_recipients as recipients
from app import customer_accounts


class PreviousCardMessagesTest(unittest.TestCase):
    def setUp(self):
        self.history = recipients.PreviousRecipientsTest('runTest')
        self.history.setUp()
        self.addCleanup(self.history.doCleanups)
        self.main, self.owner, self.pos = self.history.main, self.history.owner, self.history.pos
        self.route = '/api/customers/1/previous-card-messages'
        self.order = self.history.order

    def rows(self, client=None, route=None):
        return self.pos.get(client or self.owner, route or self.route)['rows']

    def test_recent_unique_messages_keep_blank_lines_indentation_case_and_literal_markup(self):
        message = '\n  With sympathy\n\n\tFrom <Family> & Friends\n'
        self.order(10, card_message=message.replace('\n', '\r\n'))
        self.order(11, card_message=message, created_at='2026-11-19 12:00:00')
        self.order(12, card_message='With sympathy\nFrom <Family> & Friends')
        self.order(13, card_message='with sympathy\nFrom <Family> & Friends')
        self.order(14, card_message=' \n\t')
        with patch.object(self.main.CUSTOMER_DIRECTORY, 'account_report', side_effect=AssertionError('No ledger needed')):
            rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0], {'message': message, 'order_count': 2, 'last_order': '1011', 'last_order_at': '2026-11-19 12:00:00'})
        self.assertNotEqual(rows[1]['message'], rows[2]['message'])
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT card_message FROM orders WHERE entity_id=10').fetchone()[0], message.replace('\n', '\r\n'))

    def test_imports_aliases_and_assigned_guest_orders_share_only_the_verified_buyer_history(self):
        self.order(10, customer_id=3, card_message='Linked duplicate')
        self.order(11, customer_id=None, card_message='Explicit guest link')
        self.order(12, customer_id=None, guest_email_key='buyer@example.test', card_message='Unique email buyer')
        self.order(13, customer_id=None, guest_email_key='shared@example.test', card_message='Private ambiguous email')
        self.order(14, customer_id=2, card_message='Other buyer private text')
        with closing(self.main.get_rw()) as db, db:
            customer_accounts.merge(db, 1, 3)
            customer_accounts.link_order(db, 11, 1)
        self.assertEqual({row['message'] for row in self.rows()}, {'Linked duplicate', 'Explicit guest link', 'Unique email buyer'})
        self.assertEqual(self.rows(route='/api/customers/3/previous-card-messages'), self.rows())
        self.assertEqual(self.rows(route='/api/customers/4/previous-card-messages'), [])
        self.assertEqual([row['message'] for row in self.rows(route='/api/customers/2/previous-card-messages')], ['Other buyer private text'])

    def test_real_pickup_and_taken_messages_are_available_but_inactive_and_payment_records_are_not(self):
        for eid, values in enumerate([{'order_type': 'Phone / Pickup'}, {'order_type': 'Phone / Taken'},
                                     {'status': 'Cancelled'}, {'detail_status': 'Rejected'}, {'is_draft': 1},
                                     {'order_type': 'House Account Payment'}, {}, {}], 10):
            self.order(eid, card_message=f'Message {eid}', **values)
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO fsn_orders(environment,order_id,details,received_at,state,entity_id) VALUES('production','999','{}','2026-11-19','rejected',16)")
            db.execute("INSERT INTO refunded_order_removals(entity_id,removed_at,staff_id) VALUES(17,'2026-11-19',1)")
        self.assertEqual({row['message'] for row in self.rows()}, {'Message 10', 'Message 11'})

    def test_branch_and_role_boundaries_apply_to_private_messages(self):
        self.order(10, card_message='Main branch message')
        self.order(11, card_message='West branch private message', selling_location_id=self.pos.branch)
        cashier, _, _ = self.pos.add_staff('message-cashier', [(1, 'sales'), (self.pos.branch, 'sales')])
        self.assertEqual([row['message'] for row in self.rows(cashier)], ['Main branch message'])
        self.pos.post(cashier, '/api/staff/location', {'location_id': self.pos.branch})
        self.assertEqual([row['message'] for row in self.rows(cashier)], ['West branch private message'])
        clock, _, _ = self.pos.add_staff('message-clock', [(1, 'timeclock_only')])
        self.pos.get(clock, self.route, 403)
        self.assertEqual(self.pos.client().get(self.route).status_code, 303)
        self.pos.get(self.owner, '/api/customers/999/previous-card-messages', 404)

    def test_history_is_not_truncated_and_new_messages_appear_on_next_lookup(self):
        for eid in range(10, 420):
            self.order(eid, card_message=f'Message {eid}')
        self.assertEqual(len(self.rows()), 410)
        self.order(420, card_message='Newly saved message')
        self.assertEqual(len(self.rows()), 411)
        self.assertEqual(self.rows()[0]['message'], 'Newly saved message')
