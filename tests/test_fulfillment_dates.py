"""Required scheduling and audited date corrections for customer orders."""
from contextlib import closing
import json
import unittest

import test_locations


class FulfillmentDateTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.body = {'payment_method': 'cash', 'delivery_charge': '0',
            'sender_name': 'Buyer', 'sender_address': '12 Buyer Lane', 'sender_phone': '8035550100',
            'recipient_name': 'Recipient', 'shipping_address': '14 Recipient Lane', 'recipient_phone': '8035550101',
            'items': [{'name': 'Flowers', 'price': '10'}]}

    def test_all_fulfillment_methods_require_a_valid_calendar_date_before_writes(self):
        with closing(self.main.get_db()) as db:
            before = [db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                      for table in ('orders', 'customers', 'payments', 'checkout_requests')]
        for mode in ('Delivery', 'Pickup', 'Taken', 'Wire Out'):
            for day in (None, '', ' ', '2026-02-30', '11/20/2026', '20261120', 20261120):
                body = {**self.body, 'order_type': 'Phone / ' + mode, 'delivery_date': day,
                        'pickup_time': '14:00', 'new_customer': {'name': 'Unsaved Buyer'}}
                response = self.owner.post('/api/orders', json=body)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn('fulfillment date', response.json()['error'])
        missing = self.owner.post('/api/orders', json=self.body)
        self.assertEqual(missing.status_code, 400)
        with closing(self.main.get_db()) as db:
            after = [db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                     for table in ('orders', 'customers', 'payments', 'checkout_requests')]
        self.assertEqual(before, after)
        for mode in ('Delivery', 'Pickup', 'Taken', 'Wire Out'):
            result = self.owner.post('/api/orders', json={**self.body, 'order_type': 'Phone / ' + mode,
                'delivery_date': '2026-11-25', 'pickup_time': '14:00'})
            self.assertEqual(result.status_code, 200, result.text)
            detail = self.pos.get(self.owner, f"/api/order/{result.json()['entity_id']}")
            self.assertEqual(detail['fulfillment_date'], '2026-11-25')

    def test_corrections_update_both_date_fields_audit_history_and_ticket_state(self):
        eid = self.pos.post(self.owner, '/api/orders', {**self.body, 'delivery_date': '2026-11-25'})['entity_id']
        before = self.pos.get(self.owner, f'/api/order/{eid}')['financial']
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET ticket_printed='Yes',printed_on='Yes' WHERE entity_id=?", (eid,))
        self.pos.post(self.owner, f'/api/order/{eid}/correct', {'field': 'delivery_date', 'value': '2025-12-01'})
        detail = self.pos.get(self.owner, f'/api/order/{eid}')
        self.assertEqual((detail['delivery_date'], detail['delivery_date_disp'], detail['fulfillment_date']),
                         ('2025-12-01',) * 3)
        self.assertFalse(detail['ticket_is_printed'])
        self.assertEqual(detail['financial']['invoice_total'], before['invoice_total'])
        with closing(self.main.get_db()) as db:
            audit = db.execute("SELECT old,new FROM audit_log WHERE tbl='orders' AND row_id=? AND field='delivery_date' ORDER BY id DESC LIMIT 1", (str(eid),)).fetchone()
            self.assertEqual(tuple(audit), ('2026-11-25', '2025-12-01'))
            version = db.execute("SELECT snapshot FROM order_versions WHERE entity_id=? AND kind='correct' ORDER BY id DESC LIMIT 1", (eid,)).fetchone()
            self.assertIsNotNone(version)
            self.assertEqual(json.loads(version['snapshot'])['delivery_date'], '2025-12-01')
        for invalid in (None, '', '2026-02-30', '2026-11-20T15:00:00', {}):
            self.pos.post(self.owner, f'/api/order/{eid}/correct', {'field': 'delivery_date', 'value': invalid}, 400)
        self.assertEqual(self.pos.get(self.owner, f'/api/order/{eid}')['fulfillment_date'], '2025-12-01')

    def test_pickup_corrections_keep_time_and_existing_correction_permissions(self):
        eid = self.pos.post(self.owner, '/api/orders', {**self.body, 'order_type': 'Phone / Pickup',
            'delivery_date': '2026-11-25', 'pickup_time': '14:00'})['entity_id']
        self.pos.post(self.owner, f'/api/order/{eid}/correct', {'field': 'delivery_date', 'value': '2026-11-26'})
        detail = self.pos.get(self.owner, f'/api/order/{eid}')
        self.assertEqual(detail['pickup_schedule'], '2026-11-26 · 2:00 PM')
        self.assertEqual(detail['delivery_date_disp'], '2026-11-26')
        sales, _, _ = self.pos.add_staff('date-counter', [(1, 'sales')])
        self.pos.post(sales, f'/api/order/{eid}/correct', {'field': 'delivery_date', 'value': '2026-11-27'}, 403)

    def test_older_unscheduled_orders_can_be_corrected_and_drafts_need_a_date_to_publish(self):
        sid = self.pos.post(self.owner, '/api/standing-orders', {'customer_name': 'Standing buyer',
            'description': 'Flowers', 'price': '10', 'frequency': 'weekly', 'next_date': '2026-11-25'})['id']
        eid = self.pos.post(self.owner, f'/api/standing-orders/{sid}/generate', {'next_date': '2026-11-25'})['order']['entity_id']
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET delivery_date=NULL,delivery_date_disp=NULL,payment_method='cash',sender_text='Buyer\n12 Lane\nPhone: 8035550100',recipient_text='Recipient\n14 Lane\nPhone: 8035550101' WHERE entity_id=?", (eid,))
        self.assertIsNone(self.pos.get(self.owner, f'/api/order/{eid}')['fulfillment_date'])
        self.pos.post(self.owner, f'/api/order/{eid}/draft', {'is_draft': False}, 400)
        self.pos.post(self.owner, f'/api/order/{eid}/correct', {'field': 'delivery_date', 'value': '2026-11-25'})
        self.pos.post(self.owner, f'/api/order/{eid}/draft', {'is_draft': False})

    def test_standing_orders_preserve_the_calendar_day_through_short_months(self):
        root = '/api/standing-orders'
        for frequency, dates in (
            ('monthly', ('2027-01-31', '2027-02-28', '2027-03-31')),
            ('quarterly', ('2027-01-31', '2027-04-30', '2027-07-31')),
            ('yearly', ('2028-02-29', '2029-02-28', '2030-02-28', '2031-02-28', '2032-02-29')),
            ('weekly', ('2027-01-31', '2027-02-07', '2027-02-14')),
        ):
            with self.subTest(frequency=frequency):
                sid = self.pos.post(self.owner, root, {'customer_name': 'Standing buyer',
                    'description': 'Flowers', 'price': '10', 'frequency': frequency, 'next_date': dates[0]})['id']
                for day, next_day in zip(dates, dates[1:]):
                    result = self.pos.post(self.owner, f'{root}/{sid}/generate', {'next_date': day})
                    self.assertEqual(result['next_date'], next_day)
                    eid = result['order']['entity_id']
                    self.assertEqual(self.pos.get(self.owner, f'/api/order/{eid}')['fulfillment_date'], day)
                    self.pos.post(self.owner, f'{root}/{sid}', {'description': 'Roses', 'next_date': next_day})
                    self.pos.post(self.owner, f'{root}/{sid}/generate', {'next_date': day}, 409)

    def test_standing_orders_reject_invalid_dates_and_allow_a_new_anchor(self):
        root = '/api/standing-orders'
        data = {'customer_name': 'Standing buyer', 'description': 'Flowers', 'price': '10',
                'frequency': 'monthly', 'next_date': '2027-01-31'}
        for invalid in ('2027-02-30', 'tomorrow', None, '2027-01-31T15:00:00'):
            self.pos.post(self.owner, root, {**data, 'next_date': invalid}, 400)
        self.assertEqual(self.pos.get(self.owner, root)['rows'], [])
        sid = self.pos.post(self.owner, root, data)['id']
        self.pos.post(self.owner, f'{root}/{sid}/generate', {'next_date': data['next_date']})
        self.pos.post(self.owner, f'{root}/{sid}', {'next_date': 'tomorrow'}, 400)
        self.pos.post(self.owner, f'{root}/{sid}', {'frequency': 'daily'}, 400)
        self.assertEqual(self.pos.get(self.owner, root)['rows'][0]['next_date'], '2027-02-28')
        self.pos.post(self.owner, f'{root}/{sid}', {'next_date': '2027-02-15'})
        result = self.pos.post(self.owner, f'{root}/{sid}/generate', {'next_date': '2027-02-15'})
        self.assertEqual(result['next_date'], '2027-03-15')
