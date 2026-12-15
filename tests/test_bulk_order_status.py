"""Bulk status selection preserves scope, financial protection and atomic updates."""
from contextlib import closing
from unittest.mock import patch
import unittest

import test_locations


class BulkStatusTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.addCleanup(self.pos.doCleanups)
        self.pos.setUp()
        self.main, self.owner = self.pos.main, self.pos.owner
        self.url = '/api/orders/bulk-status'

    def seed(self, count=2, location=1, status='Order Received', prefix='BULK'):
        with closing(self.main.get_rw()) as db, db:
            start = db.execute('SELECT coalesce(max(entity_id),0)+1 FROM orders').fetchone()[0]
            ids = list(range(start, start+count))
            db.executemany('''INSERT INTO orders(entity_id,increment_id,status,detail_status,customer_name,
                shipping_name,created_at,delivery_date,order_type,selling_location_id,fulfillment_location_id)
                VALUES (?,?,'processing',?,?,?,'2026-11-22','2026-11-23',
                'Phone / Delivery',?,?)''', [(eid, f'{prefix}-{eid}', status, prefix+' Customer', prefix+' Recipient', location, location) for eid in ids])
            return ids

    def selection(self, client=None, query='q=BULK'):
        return self.pos.get(client or self.owner, '/api/orders/status-selection?' + query)['rows']

    def payload(self, rows, status='In Progress'):
        return {'orders': [{k: row[k] for k in ('entity_id','status_revision')} for row in rows], 'status': status}

    def statuses(self, ids):
        with closing(self.main.get_db()) as db:
            return [db.execute('SELECT detail_status FROM orders WHERE entity_id=?',(eid,)).fetchone()[0] for eid in ids]

    def test_all_matching_ignores_paging_and_uses_exact_filters_and_location(self):
        ids = self.seed(57)
        self.seed(1, self.pos.branch)
        self.seed(1, prefix='OTHER')
        rows = self.selection(query='q=BULK&page=2&pageSize=5&status=Order%20Received&type=Phone%20%2F%20Delivery&date_from=2026-11-22&date_to=2026-11-22')
        self.assertEqual([r['entity_id'] for r in rows], ids)
        page = self.pos.get(self.owner, '/api/orders?q=BULK&pageSize=5&page=2')
        self.assertEqual(page['total'], 57)
        self.assertEqual(len(page['rows']), 5)
        self.assertEqual(page['rows'][0]['status_revision'], next(r['status_revision'] for r in rows if r['entity_id']==page['rows'][0]['entity_id']))
        self.assertEqual(self.selection(query='q=NOT-PRESENT'), [])
        result = self.pos.post(self.owner,self.url,self.payload(rows))
        self.assertEqual(result['updated'],57)
        self.assertEqual(self.statuses(ids),['In Progress']*57)
        self.pos.post(self.owner, '/api/staff/location', {'location_id': None})
        self.assertEqual(len(self.selection()), 58)

    def test_selected_rows_update_with_audit_versions_and_unchanged_counts(self):
        ids = self.seed(3)
        rows = self.selection()
        with closing(self.main.get_db()) as db:
            payments = list(db.execute('SELECT * FROM payments'))
        first = self.pos.post(self.owner, self.url, self.payload(rows[:2]))
        self.assertEqual((first['selected'], first['updated'], first['unchanged']), (2,2,0))
        self.assertEqual(self.statuses(ids), ['In Progress','In Progress','Order Received'])
        again = self.pos.post(self.owner, self.url, self.payload(self.selection()[:2]))
        self.assertEqual((again['updated'],again['unchanged']), (0,2))
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM order_versions WHERE kind='status'").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM audit_log WHERE tbl='orders' AND field='detail_status'").fetchone()[0],2)
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM payments')],[tuple(r) for r in payments])

    def test_stale_or_deleted_selection_prevents_every_write(self):
        ids = self.seed()
        rows = self.selection()
        self.pos.post(self.owner, f'/api/order/{ids[1]}/status', {'status':'Ready for Delivery'})
        result = self.pos.post(self.owner, self.url, self.payload(rows), 409)
        self.assertIn('No orders updated', result['error'])
        self.assertEqual(self.statuses(ids), ['Order Received','Ready for Delivery'])
        rows = self.selection()
        with closing(self.main.get_rw()) as db, db:
            db.execute('DELETE FROM order_versions WHERE entity_id=?',(ids[1],))
            db.execute('DELETE FROM orders WHERE entity_id=?',(ids[1],))
        self.pos.post(self.owner, self.url, self.payload(rows),403)
        self.assertEqual(self.statuses(ids[:1]), ['Order Received'])

    def test_cancel_refund_protection_is_atomic_and_preserves_financial_rows(self):
        ids = self.seed()
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO payments(entity_id,method,amount) VALUES (?,'cash',20)",(ids[1],))
            before = [tuple(r) for r in db.execute('SELECT * FROM payments')]
        self.pos.post(self.owner, self.url, self.payload(self.selection(),'Cancelled'),409)
        self.assertEqual(self.statuses(ids), ['Order Received']*2)
        with closing(self.main.get_db()) as db:
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM payments')],before)
            self.assertEqual(db.execute("SELECT count(*) FROM order_versions WHERE kind='status'").fetchone()[0],0)

    def test_roles_locations_and_removed_records_cannot_be_bypassed(self):
        ids = self.seed()
        cashier,_,_ = self.pos.add_staff('bulk-cashier', [(1,'sales')])
        clock,_,_ = self.pos.add_staff('bulk-clock', [(1,'timeclock_only')])
        rows = self.selection(cashier)
        self.pos.post(cashier, self.url, self.payload(rows,'Cancelled'),403)
        self.pos.get(clock, '/api/orders/status-selection',403)
        self.pos.post(clock, self.url, self.payload(rows),403)
        self.assertEqual(self.pos.client().post(self.url,json=self.payload(rows)).status_code,303)
        self.seed(1,self.pos.branch,prefix='REMOTE')
        self.pos.post(self.owner,'/api/staff/location',{'location_id':self.pos.branch})
        remote = self.selection(query='q=REMOTE')
        self.pos.post(self.owner,'/api/staff/location',{'location_id':1})
        self.pos.post(cashier,self.url,self.payload(rows + remote),403)
        with closing(self.main.get_rw()) as db, db:
            db.execute('INSERT INTO refunded_order_removals VALUES (?,?,?)',(ids[1],self.main.now_iso(),1))
        self.pos.post(self.owner,self.url,self.payload(rows),403)
        self.assertEqual(self.statuses(ids), ['Order Received']*2)

    def test_reopening_requires_manager_and_single_status_keeps_same_rules(self):
        ids = self.seed(status='Cancelled')
        cashier,_,_ = self.pos.add_staff('bulk-reopen',[(1,'sales')])
        rows = self.selection(cashier)
        self.pos.post(cashier,self.url,self.payload(rows),403)
        self.pos.post(cashier,f'/api/order/{ids[0]}/status',{'status':'In Progress'},403)
        self.pos.post(self.owner,self.url,self.payload(rows))
        self.assertEqual(self.statuses(ids),['In Progress']*2)

    def test_malformed_or_duplicate_input_is_rejected(self):
        self.seed(1)
        good = self.payload(self.selection())
        invalid = [{}, {'orders':[],'status':'In Progress'}, {**good,'status':'Invalid'},
                   {**good,'status':['Cancelled']}, {**good,'all':True},
                   {**good,'orders':good['orders']*2},
                   {**good,'orders':[{'entity_id':True,'status_revision':'0'*64}]},
                   {**good,'orders':[{'entity_id':2,'status_revision':'bad'}]},
                   {**good,'orders':[{'entity_id':2}]}]
        for body in invalid:
            with self.subTest(body=body): self.pos.post(self.owner,self.url,body,400)
        with patch.object(self.main,'BULK_ORDER_LIMIT',0):
            self.pos.get(self.owner,'/api/orders/status-selection?q=BULK',400)

    def test_existing_fsn_queue_only_runs_for_new_delivery_transition_and_rolls_back_errors(self):
        ids = self.seed()
        with patch.object(self.main.fsn_orders,'queue_delivery') as queue:
            self.pos.post(self.owner,self.url,self.payload(self.selection(),'Taken/Delivered'))
            self.assertEqual([call.args[1] for call in queue.call_args_list],ids)
            queue.reset_mock()
            self.pos.post(self.owner,self.url,self.payload(self.selection(),'Taken/Delivered'))
            queue.assert_not_called()
        rows = self.selection()
        original = self.main.save_version
        def fail_second(db,eid,*args):
            if eid==ids[1]: raise RuntimeError('Injected storage failure')
            return original(db,eid,*args)
        with patch.object(self.main,'save_version',side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError,'Injected storage'):
                self.owner.post(self.url,json=self.payload(rows))
        self.assertEqual(self.statuses(ids),['Taken/Delivered']*2)

    def test_today_quick_action_only_completes_open_local_deliveries_once(self):
        ids = self.seed(11)
        self.seed(1, location=self.pos.branch)
        with closing(self.main.get_rw()) as db, db:
            for index, assignment in enumerate((
                "detail_status='Ready for Delivery'", "detail_status='Out for Delivery'",
                "order_type='Phone / Pickup'", "channel_suffix='PU-COD'", "order_type='Walk-In / Taken'",
                "channel_suffix='Wire Out-HA'", "detail_status='Taken/Delivered'", "status='canceled'",
                "is_draft=1", "detail_status='Completed'",
            )):
                db.execute(f"UPDATE orders SET {assignment} WHERE entity_id=?", (ids[index],))
        user, _, _ = self.pos.add_staff('today-counter', [(1, 'sales')])
        schedule = '/api/deliveries?date=2026-11-23&all=1&scope=sales'
        def available():
            return [r for r in self.pos.get(user, schedule)['rows'] if r.get('can_mark_delivered')]
        rows = available()
        self.assertEqual([r['entity_id'] for r in rows], [ids[0], ids[1], ids[-1]])
        body = dict(self.payload(rows[:2], 'Taken/Delivered'), delivery_day='2026-11-23')
        with patch.object(self.main.fsn_orders, 'queue_delivery') as queue:
            result = self.pos.post(user, self.url, body)
            self.assertEqual(result['updated'], 2)
            self.assertEqual([call.args[1] for call in queue.call_args_list], ids[:2])
            self.pos.post(user, self.url, body, 409)
            self.assertEqual(queue.call_count, 2)
        self.assertEqual([r['entity_id'] for r in available()], [ids[-1]])
        self.assertEqual(self.statuses(ids[:3]), ['Taken/Delivered', 'Taken/Delivered', 'Order Received'])

    def test_today_changes_selected_pickups_and_deliveries_on_another_date(self):
        ids = self.seed(6)
        with closing(self.main.get_rw()) as db, db:
            db.executemany("UPDATE orders SET delivery_date='2026-11-24' WHERE entity_id=?", [(eid,) for eid in ids[:-1]])
            for eid, assignment in zip(ids[1:], ("order_type='Phone / Pickup'", "channel_suffix='PU-HA'",
                                                 "order_type='Phone / Wire Out'", "is_draft=1")):
                db.execute(f"UPDATE orders SET {assignment} WHERE entity_id=?", (eid,))
        clerk, _, _ = self.pos.add_staff('today-status', [(1, 'sales')])
        schedule = '/api/deliveries?date=2026-11-24&all=1&scope=sales'
        def available():
            return [r for r in self.pos.get(clerk, schedule)['rows'] if 'status_revision' in r]
        rows = available()
        self.assertEqual([r['entity_id'] for r in rows], ids[:4])
        self.assertEqual([r['can_mark_delivered'] for r in rows], [True, False, False, False])
        body = dict(self.payload(rows[:2]), order_day='2026-11-24')
        self.pos.post(clerk, self.url, dict(body, status='Cancelled'), 403)
        self.pos.post(clerk, self.url, dict(self.payload(rows, 'Taken/Delivered'), delivery_day='2026-11-24'), 409)
        self.assertEqual(self.pos.post(clerk, self.url, body)['updated'], 2)
        self.pos.post(clerk, self.url, body, 409)
        self.assertEqual(self.statuses(ids), ['In Progress'] * 2 + ['Order Received'] * 4)
        pickups = dict(self.payload(available()[1:3], 'Taken/Delivered'), order_day='2026-11-24')
        self.assertEqual(self.pos.post(clerk, self.url, pickups)['updated'], 2)
        self.assertEqual(self.statuses(ids), ['In Progress'] + ['Taken/Delivered'] * 2 + ['Order Received'] * 3)
        corrections = dict(self.payload(available()[2:], 'Ready for Delivery'), order_day='2026-11-24')
        self.assertEqual(self.pos.post(clerk, self.url, corrections)['updated'], 2)
        self.assertEqual(self.statuses(ids[2:4]), ['Ready for Delivery'] * 2)

    def test_today_general_status_revalidates_the_entire_selection(self):
        ids = self.seed()
        body = dict(self.payload(self.selection(), 'Ready for Delivery'), order_day='2026-11-23')
        for invalid in (None, '', '2026-02-29'):
            self.pos.post(self.owner, self.url, dict(body, order_day=invalid), 400)
        self.pos.post(self.owner, self.url, dict(body, delivery_day='2026-11-23', status='Taken/Delivered'), 400)
        for change in ("delivery_date='2026-11-24'", "delivery_date='2026-11-23',is_draft=1",
                       "is_draft=0,status='void'"):
            with closing(self.main.get_rw()) as db, db:
                db.execute(f"UPDATE orders SET {change} WHERE entity_id=?", (ids[1],))
            self.pos.post(self.owner, self.url, body, 409)
            self.assertEqual(self.statuses(ids), ['Order Received'] * 2)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET status='processing' WHERE entity_id=?", (ids[1],))
            db.execute("INSERT INTO delivery_log_proof(entity_id,driver_id,delivered_at) VALUES (?,?,?)",
                       (ids[1], 1, self.main.now_iso()))
        self.pos.post(self.owner, self.url, body, 409)
        self.assertEqual(self.statuses(ids), ['Order Received'] * 2)
        refreshed = self.pos.get(self.owner, '/api/deliveries?date=2026-11-23&all=1&scope=sales')['rows']
        self.assertFalse(refreshed[1]['can_mark_delivered'])
        self.assertTrue(refreshed[1]['delivery_recorded'])
        self.pos.post(self.owner, self.url, dict(self.payload(refreshed), order_day='2026-11-23'))
        self.assertEqual(self.statuses(ids), ['In Progress'] * 2)
        with closing(self.main.get_db()) as db:
            self.assertIsNotNone(db.execute("SELECT * FROM delivery_log_proof WHERE entity_id=?", (ids[1],)).fetchone())

    def test_today_keeps_paper_delivery_separate_from_the_editable_order_status(self):
        eid = self.seed(1)[0]
        with closing(self.main.get_rw()) as db, db:
            db.execute("""INSERT INTO delivery_log_paper(entity_id,location_id,driver_id,created_by,request_key,
                delivery_day,recorded_at,destination) VALUES (?,1,1,1,'paper','2026-11-23',?,'Garden')""",
                (eid, self.main.now_iso()))
        schedule = '/api/deliveries?date=2026-11-23&all=1&scope=sales'
        row = self.pos.get(self.owner, schedule)['rows'][0]
        self.assertEqual(row['detail_status'], 'Taken/Delivered')
        self.assertFalse(row['can_mark_delivered'])
        self.pos.post(self.owner, self.url, dict(self.payload([row]), order_day='2026-11-23'))
        changed = self.pos.get(self.owner, schedule)['rows'][0]
        self.assertEqual(changed['order_status'], 'In Progress')
        self.assertEqual(changed['detail_status'], 'Taken/Delivered')
        self.assertTrue(changed['delivery_recorded'])

    def test_today_rechecks_date_method_and_proof_under_the_write_lock(self):
        ids = self.seed()
        body = dict(self.payload(self.selection(), 'Taken/Delivered'), delivery_day='2026-11-23')
        self.pos.post(self.owner, self.url, dict(body, delivery_day=None), 400)
        self.pos.post(self.owner, self.url, dict(body, status='Cancelled'), 400)
        for change in ("delivery_date='2026-11-24'", "delivery_date='2026-11-23',order_type='Phone / Pickup'",
                       "order_type='Phone / Wire Out'", "order_type='Phone / Delivery',is_draft=1"):
            with closing(self.main.get_rw()) as db, db:
                db.execute(f"UPDATE orders SET {change} WHERE entity_id=?", (ids[1],))
            self.pos.post(self.owner, self.url, body, 409)
            self.assertEqual(self.statuses(ids), ['Order Received'] * 2)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET is_draft=0 WHERE entity_id=?", (ids[1],))
            db.execute("INSERT INTO delivery_log_proof(entity_id,driver_id,delivered_at) VALUES (?,?,?)",
                       (ids[1], 1, self.main.now_iso()))
        self.pos.post(self.owner, self.url, body, 409)
        self.assertEqual(self.statuses(ids), ['Order Received'] * 2)


if __name__ == '__main__': unittest.main()
