"""Financial read reuse must preserve exact balances and observe every committed write."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app import financials, receivables, customer_accounts


class FinancialReadCacheTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / 'pos.sqlite'
        self.writer = sqlite3.connect(self.path)
        self.addCleanup(self.writer.close)
        self.writer.row_factory = sqlite3.Row
        self.writer.executescript(Path('src/schema.sql').read_text())
        self.writer.execute('ALTER TABLE orders ADD COLUMN is_draft INTEGER NOT NULL DEFAULT 0')
        self.writer.executemany('INSERT INTO customers(customer_id,name,email) VALUES (?,?,?)',
                               [(1,'First','first@example.test'),(2,'Second','second@example.test'),(3,'Third','third@example.test')])
        self.writer.executemany('''INSERT INTO orders(entity_id,increment_id,customer_id,created_at,
            grand_total,tax,total_paid,payment_method_print,source) VALUES (?,?,?,'2026-11-20',100,7,?,?,?)''',
            [(1,'100-HA',1,0,'House Account','clone'),(2,'200-HA',2,25,'House Account','clone'),
             (3,'duplicate',1,100,'Cash','archive'),(4,'duplicate',3,100,'Cash','archive')])
        self.writer.commit()
        self.cache = receivables.CustomerDirectory()
        self.addCleanup(self.cache.close)

    def test_period_ledger_matches_full_history_across_dates_edits_duplicates_and_reversals(self):
        with self.writer as db:
            db.execute("UPDATE orders SET created_at='2026-11-21 01:00:00' WHERE entity_id IN (1,3,4)")
            db.execute("UPDATE orders SET created_at=NULL,order_date_disp='11/19/2026' WHERE entity_id=2")
            db.execute("CREATE TABLE order_edit_balances(entity_id INTEGER PRIMARY KEY, balance_cents INTEGER)")
            db.execute("INSERT INTO order_edit_balances VALUES(3,NULL)")
            snapshot = financials.OrderLedger(db).entries[2]
            db.execute("CREATE TABLE order_reversals(entity_id INTEGER,posted_at TEXT,snapshot TEXT,cents INTEGER,tax_cents INTEGER)")
            db.execute("INSERT INTO order_reversals VALUES(2,'2026-11-23T01:00:00Z',?,10000,700)", (json.dumps(snapshot),))
        with self.cache.read(self.path) as db:
            full = financials.OrderLedger(db)
            for start, end in [('2026-11-19', '2026-11-19'), ('2026-11-20', '2026-11-20'),
                               ('2026-11-21', None), (None, '2026-11-18'), ('2026-11-22', '2026-11-22')]:
                scoped = self.cache.period_ledger(db, start, end)
                self.assertIs(scoped, self.cache.period_ledger(db, start, end))
                self.assertEqual(scoped.selection(start, end), full.selection(start, end))
            self.assertEqual(set(scoped.entries), {2})
            self.assertTrue(scoped.selection(start, end)[0]['order_reversal'])
        with self.writer:
            self.writer.execute("UPDATE orders SET created_at='2026-11-22' WHERE entity_id=1")
        with self.cache.read(self.path) as db:
            self.assertEqual(set(self.cache.period_ledger(db, start, end).entries), {1, 2})
            self.assertIs(self.cache.period_ledger(db, None, None), self.cache.company_ledger(db))
            self.assertIs(self.cache.period_ledger(db, start, end), self.cache.company_ledger(db))

    def test_reuses_ledger_across_reports_and_invalidates_after_payment_and_merge(self):
        with patch.object(financials,'OrderLedger',wraps=financials.OrderLedger) as build:
            with self.cache.read(self.path) as db:
                first = self.cache.company_ledger(db)
                baseline = self.cache.company_report(db).report({})
            with self.cache.read(self.path) as db:
                self.assertIs(self.cache.company_ledger(db),first)
                self.assertEqual(self.cache.company_report(db).report({}),baseline)
                self.assertEqual(build.call_count,1)
            with self.writer:
                self.writer.execute('UPDATE orders SET total_paid=10 WHERE entity_id=1')
            with self.cache.read(self.path) as db:
                updated = self.cache.company_ledger(db)
                self.assertIsNot(updated,first)
                self.assertEqual(updated.entries[1]['due'],9000)
                self.assertEqual(self.cache.company_report(db).customer_summary('customer:1')[0]['open_balance'],90)
                self.assertEqual(build.call_count,2)
            with self.writer:
                customer_accounts.merge(self.writer,1,2)
            with self.cache.read(self.path) as db:
                report = self.cache.company_report(db)
                self.assertEqual(report.customer_summary('customer:1')[0]['open_balance'],165)
                self.assertNotIn('customer:2',report.accounts.profiles)
                self.assertEqual(build.call_count,3)

    def test_receivables_sort_search_and_review_reuse_one_overview_until_a_commit(self):
        with self.cache.read(self.path) as db:
            model=self.cache.company_report(db)
            expected=receivables.Receivables(db,financials.OrderLedger(db))
            options=[{}, {'sort':'name','dir':'ASC'}, {'sort':'open_balance','dir':'ASC'}, {'q':'First'},
                     {'view':'current'}, {'view':'archive'}, {'view':'archive_resolved'}, {'view':'review'}]
            with patch.object(model,'report_overview',wraps=model.report_overview) as overview:
                for params in options:
                    self.assertEqual(self.cache.receivables_page(db,params),expected.report(params))
                self.assertEqual(overview.call_count,1)
                response=self.cache.receivables_page(db,{})
                response['rows'][0]['open_balance']=99999
                self.assertEqual(self.cache.receivables_page(db,{}),expected.report({}))
        with self.writer:
            self.writer.execute('UPDATE orders SET total_paid=10 WHERE entity_id=1')
        with self.cache.read(self.path) as db:
            self.assertEqual(self.cache.receivables_page(db,{})['open_balance'],165)
            self.assertIsNot(self.cache.company_report(db),model)

    def test_due_report_limits_ledger_and_preserves_guest_names_and_conflicting_references(self):
        with self.writer:
            self.writer.execute("UPDATE orders SET payment_method='on-account' WHERE entity_id=3")
            self.writer.executemany("""INSERT INTO orders(entity_id,increment_id,customer_email,customer_name,
                grand_total,total_paid,source,created_at,payment_method) VALUES (?,?,?,?,50,?,'clone','2026-11-21',?)""",
                [(5,'500-HA (copy)','guest@example.test','Earlier',0,''),
                 (6,'600','guest@example.test','Latest',50,'Cash'),
                 (7,'700','other@example.test','Other',50,'Cash')])
        with self.cache.read(self.path) as db:
            expected = receivables.Receivables(db, financials.OrderLedger(db))
            scoped = self.cache.due_report(db)
            self.assertEqual(set(scoped.ledger.entries), {1, 2, 3, 4, 5})
            for params in ({}, {'q':'Latest'}, {'view':'review'}, {'view':'archive'}, {'view':'current'}):
                self.assertEqual(self.cache.receivables_page(db, params), expected.report(params))
            self.assertEqual(self.cache.receivables_page(db, {'q':'Latest'})['total'], 1)
            self.assertEqual(receivables.collection_accounts(db, company=True, directory=self.cache),
                             receivables.collection_accounts(db, company=True))
            self.assertEqual(set(self.cache.company_ledger(db).entries), set(range(1, 8)))

    def test_account_reads_keep_conflicting_duplicates_and_multiple_recent_accounts(self):
        with patch.object(financials,'OrderLedger',wraps=financials.OrderLedger) as build:
            with self.cache.read(self.path) as db:
                first=self.cache.account_report(db,'customer:1')
                self.assertEqual(set(first.ledger.entries),{1,3,4})
                second=self.cache.account_report(db,'customer:2')
                self.assertEqual(set(second.ledger.entries),{2})
            with self.cache.read(self.path) as db:
                self.assertIs(self.cache.account_report(db,'customer:1'),first)
                self.assertIs(self.cache.account_report(db,'customer:2'),second)
                self.assertEqual(build.call_count,2)
                expected=receivables.Receivables(db,financials.OrderLedger(db))
                for key in ('customer:1','customer:2'):
                    self.assertEqual(self.cache.account_report(db,key).customer_summary(key),expected.customer_summary(key))

    def test_legacy_review_and_report_outputs_match_uncached_models(self):
        with self.writer:
            self.writer.execute("UPDATE orders SET source='archive',total_paid=100 WHERE entity_id=1")
            self.writer.execute("INSERT INTO payments(entity_id,method,raw) VALUES(1,'online','Captured amount of $100.00.')")
            old=receivables.Receivables(self.writer,financials.OrderLedger(self.writer,capture_pattern=financials.LEGACY_CAPTURE)).invoice(1)
            receivables.save_review(self.writer,1,2500,old['evidence'],'Fixture statement','2026-11-21')
        with self.cache.read(self.path) as db:
            full=receivables.Receivables(db,financials.OrderLedger(db))
            cached=self.cache.company_report(db)
            self.assertEqual(cached.invoice(1),full.invoice(1))
            self.assertEqual(cached.invoice(1)['open_balance'],2500)
            self.assertEqual(cached.report({}),full.report({}))
            # Editing a response cannot change the cached financial ledger.
            response=cached.report({})
            response['rows'][0]['open_balance']=99999
            self.assertEqual(cached.report({}),full.report({}))

    def test_concurrent_requests_build_once_and_next_snapshot_observes_wal_commit(self):
        def load(_):
            with self.cache.read(self.path) as db:
                return id(self.cache.company_ledger(db))
        with patch.object(financials,'OrderLedger',wraps=financials.OrderLedger) as build:
            with ThreadPoolExecutor(max_workers=4) as pool:
                ids=list(pool.map(load,range(8)))
            self.assertEqual(len(set(ids)),1)
            self.assertEqual(build.call_count,1)
        with self.cache.read(self.path) as db:
            before=self.cache.company_ledger(db)
            with self.writer:
                self.writer.execute('UPDATE orders SET grand_total=110 WHERE entity_id=1')
            self.assertEqual(db.execute('SELECT grand_total FROM orders WHERE entity_id=1').fetchone()[0],100)
            self.assertIs(self.cache.company_ledger(db),before)
        with self.cache.read(self.path) as db:
            self.assertEqual(self.cache.company_ledger(db).entries[1]['invoice_total'],11000)

    def test_database_replacement_cannot_reuse_previous_database_balances(self):
        with self.cache.read(self.path) as db:
            before=self.cache.company_ledger(db)
        replacement=self.path.with_name('replacement.sqlite')
        with closing(sqlite3.connect(replacement)) as other:
            self.writer.backup(other)
            other.execute('UPDATE orders SET grand_total=120 WHERE entity_id=1')
            other.commit()
            other.execute('PRAGMA journal_mode=DELETE')
        self.writer.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.writer.close()
        os.replace(replacement,self.path)
        with self.cache.read(self.path) as db:
            self.assertIsNot(self.cache.company_ledger(db),before)
            self.assertEqual(self.cache.company_ledger(db).entries[1]['invoice_total'],12000)


class FinancialReadApiTest(unittest.TestCase):
    def setUp(self):
        import test_locations
        self.pos=test_locations.LocationTest('runTest');self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main,self.owner=self.pos.main,self.pos.owner
        with closing(self.main.get_rw()) as db,db:
            db.execute("INSERT INTO customers(customer_id,name,email) VALUES(1,'Cache Buyer','buyer@example.test')")
            db.executemany("""INSERT INTO orders(entity_id,increment_id,customer_id,grand_total,total_paid,tax,source,
                created_at,payment_method,house_account_due_date,selling_location_id)
                VALUES(?,?,?,100,0,0,'clone','2026-11-20','house_account','2026-12-20',?)""",
                [(2,'2-HA',1,1),(3,'3-HA',1,self.pos.branch),(4,'4-HA',None,1)])

    def test_search_reuses_contacts_across_screens_and_refreshes_after_edits(self):
        with closing(self.main.get_rw()) as db, db:
            db.executemany("INSERT INTO customers(customer_id,name,phone) VALUES(?,?,?)",
                           [(i, f"Orchid {i:02}", "(803) 555-0111") for i in range(2, 15)])
        expected = [f"Orchid {i:02}" for i in range(2, 12)]
        self.main.CUSTOMER_CONTACTS.close()
        with patch.object(customer_accounts, 'Accounts', wraps=customer_accounts.Accounts) as build:
            rows = self.pos.get(self.owner, '/api/collections/accounts?q=803555')['rows']
            self.assertEqual([r['name'] for r in rows], expected)
            self.assertEqual([r['name'] for r in self.pos.get(self.owner, '/api/customers/search?q=orchid')], expected)
            self.assertEqual(build.call_count, 1)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE customers SET name='Azalea' WHERE customer_id=2")
            changed = self.pos.get(self.owner, '/api/collections/accounts?q=azalea')['rows']
            self.assertEqual([r['customer_id'] for r in changed], [2])
            self.assertEqual(build.call_count, 2)

    def test_payment_date_independent_of_invoice_and_aging_skips_payment_history(self):
        self.pos.post(self.owner, '/api/staff/register', {'register_id':1})
        self.pos.post(self.owner, '/api/collections/2', {'amount':'10','method':'cash','request_key':'older-invoice-payment'})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE invoice_collections SET collected_at='2026-12-04T01:00:00Z' WHERE entity_id=2")
        query = '?from=2026-12-03&to=2026-12-03'
        with patch.object(financials, 'OrderLedger', wraps=financials.OrderLedger) as build:
            activity = self.pos.get(self.owner, '/api/reports/recorded-activity' + query)
            self.assertEqual(activity['totals']['payments'], 10)
            self.assertEqual(build.call_count, 0)
            summary = self.pos.get(self.owner, '/api/reports/pos-summary' + query)
            metrics = {row['label']: row['value'] for row in summary['metrics']}
            self.assertEqual((metrics['Total invoiced'], metrics['POS money received']), (0, 10))
            self.assertEqual(set(build.call_args.kwargs['entity_ids']), set())
        with patch.object(self.main.location_api, 'collection_activity', side_effect=AssertionError):
            aging = self.pos.get(self.owner, '/api/reports/ar-aging?as_of=2026-12-22')
            self.assertEqual(aging['metrics'][0]['value'], 90)  # Only the selected shop's balance.

    def test_due_report_keeps_email_availability_fresh_and_refreshes_after_payment(self):
        self.pos.post(self.owner,'/api/staff/register',{'register_id':1})
        with patch.object(self.main.statement_email,'available',side_effect=[False,True]):
            before=self.pos.get(self.owner,'/api/reports/accounts-receivable?view=open')
            repeat=self.pos.get(self.owner,'/api/reports/accounts-receivable?sort=name')
        self.assertFalse(before['statement_email_available'])
        self.assertTrue(repeat['statement_email_available'])
        self.assertTrue(all(row['statement_email_available'] for row in repeat['rows']))
        self.assertEqual(before['open_balance'],200)
        self.pos.post(self.owner,'/api/collections/2',{'amount':'10','method':'cash','request_key':'due-overview-payment'})
        after=self.pos.get(self.owner,'/api/reports/accounts-receivable?view=open')
        self.assertEqual(after['open_balance'],190)

    def test_pos_warms_once_and_reuses_balances_across_register_and_collection_reads(self):
        collector, _, _ = self.pos.add_staff('due-collector', [(1, 'sales'), (1, 'collect')])
        self.pos.post(self.owner, '/api/staff/register', {'register_id': 1})
        self.main.CUSTOMER_DIRECTORY.close()
        with patch.object(financials, 'OrderLedger', wraps=financials.OrderLedger) as build:
            self.assertEqual(collector.get('/pos').status_code, 200)
            self.assertEqual(build.call_count, 0)
            self.assertEqual(self.owner.get('/pos').status_code, 200)
            self.assertEqual(build.call_count, 1)
            self.assertEqual(set(build.call_args.kwargs['entity_ids']), {2, 3, 4})
            due = self.pos.get(self.owner, '/api/reports/accounts-receivable?view=open')
            self.assertEqual(due['open_balance'], 200)
            for endpoint in ('/api/register/open-accounts', '/api/collections/open-accounts'):
                self.assertEqual(self.pos.get(self.owner, endpoint)['balance_cents'], 20000)
                self.assertEqual(self.pos.get(collector, endpoint)['balance_cents'], 10000)
            self.assertEqual(self.pos.get(self.owner, '/api/collections/accounts/1')['open_balance'], 200)
            self.assertEqual(self.pos.get(self.owner, '/api/collections/accounts/1/invoices/2')['entity_id'], 2)
            self.assertEqual(build.call_count, 1)

    def test_ticket_reads_do_not_build_a_company_ledger_and_keep_unlinked_balance_unknown(self):
        with patch.object(financials,'OrderLedger',wraps=financials.OrderLedger) as build:
            order=self.pos.get(self.owner,'/api/order/2')
            self.assertEqual(order['financial']['due'],100)
            self.assertTrue(all(call.kwargs.get('entity_id') is not None or call.kwargs.get('entity_ids') is not None
                                for call in build.call_args_list))
        order=self.pos.get(self.owner,'/api/order/4')
        self.assertIsNone(order['financial']['due'])
        self.assertIsNone(order['billing_account_key'])
        self.assertIn('verified buyer',order['billing_review_reason'])

    def test_cached_reports_keep_location_filtering_and_rebuild_after_collection(self):
        cashier,_,_=self.pos.add_staff('cache-cashier',[(1,'sales')])
        self.pos.post(self.owner,'/api/staff/register',{'register_id':1})
        with patch.object(financials,'OrderLedger',wraps=financials.OrderLedger) as build:
            first=self.pos.get(self.owner,'/api/reports/summary')
            self.pos.get(self.owner,'/api/reports/recorded-activity')
            self.assertEqual(build.call_count,1)
            self.assertEqual(first['totals']['billed'],220)
            self.pos.get(cashier,'/api/reports/accounts-receivable',403)
        self.pos.post(self.owner,'/api/collections/2',{'amount':'10','method':'cash','request_key':'cache-fresh-payment'})
        order=self.pos.get(self.owner,'/api/order/2')
        self.assertEqual(order['financial']['due'],90)
        self.pos.post(self.owner,'/api/staff/location',{'location_id':self.pos.branch})
        second=self.pos.get(self.owner,'/api/reports/summary')
        self.assertEqual(second['totals']['billed'],100)
        self.pos.get(cashier,'/api/order/3',403)


if __name__=='__main__': unittest.main()
