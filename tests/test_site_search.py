"""Global contains search finds buyers, recipients, addresses and items without crossing order scope."""
from contextlib import closing
import unittest

import test_locations
from app import customer_accounts


class SiteSearchTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest('runTest')
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner

    def order(self, **extra):
        return self.pos.post(self.owner, '/api/orders', {'payment_method': 'cash',
            'new_customer': {'name': 'Avery Baxter', 'company': 'Magnolia Memorial', 'email': 'avery@example.test',
                             'phone': '(803) 555-0100', 'street': '88 River Walk', 'city': 'Orangeburg', 'state': 'SC', 'zip': '29115'},
            'recipient_text': 'Jordan Family\nEvergreen Lodge\n14 Recipient Lane\n(555) 123-0100',
            'delivery_instructions': 'Leave near the silver bell', 'card_message': 'With our warmest condolences',
            'items': [{'name': 'Midnight Violet Bouquet', 'price': '20'}], 'delivery_charge': '0', **extra})['entity_id']

    def search(self, query, **params):
        response = self.owner.get('/api/search', params={'q': query, **params})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_card_matches_are_distinct_from_text_and_scoped_to_visible_orders(self):
        card = self.order()
        text = self.order(card_message='Reference 0091')
        hidden = self.order()
        with closing(self.main.get_rw()) as db, db:
            db.executemany("INSERT INTO imported_order_cards(entity_id,last_four,brand,expiry) VALUES(?,'0091','Visa','0629')",
                           [(card,), (hidden,)])
            db.execute("UPDATE orders SET selling_location_id=2 WHERE entity_id=?", (hidden,))
        combined = self.search('0091')['orders']
        self.assertEqual([r['entity_id'] for r in combined], [card, text])
        self.assertTrue(combined[0]['card_match'])
        self.assertNotIn('card_match', combined[1])
        manager, _, _ = self.pos.add_staff('search-manager', [(1, 'manager')])
        for url, key in (('/api/search', 'orders'), ('/api/orders', 'rows'), ('/api/orders/status-selection', 'rows')):
            def lookup(q, client=self.owner, **params):
                return client.get(url, params={'q': q, **params})
            exact = lookup('CARD: 0091').json()
            self.assertEqual([r['entity_id'] for r in exact[key]], [card])
            self.assertEqual(exact.get('order_results', exact)['total'], 1)
            self.assertEqual(lookup('card:0629').json()[key], [])
            self.assertEqual(lookup('card:0091', manager).status_code, 403)
            for bad in ('card:', 'card:091', 'card:00091', 'card:%091', 'card:００９１'):
                self.assertEqual(lookup(bad).status_code, 400)
            if url != '/api/search':
                self.assertEqual(lookup('card:0091', date_to='1999-01-01').json()[key], [])
            if url != '/api/orders/status-selection':
                ordinary = lookup('0091', manager).json()[key]
                self.assertEqual([r['entity_id'] for r in ordinary], [text])
                self.assertNotIn('card_match', ordinary[0])

    def test_contains_matches_customer_profiles_and_associated_orders(self):
        eid = self.order()
        for text in ('bax', 'MAGNOLIA', 'avery@', 'river', 'Orangeburg', '29115', '803555'):
            with self.subTest(text=text):
                result = self.search(text)
                self.assertEqual(len(result['customers']), 1)
                self.assertIn(eid, [order['entity_id'] for order in result['orders']])
                self.assertEqual(result['customers'][0]['company'], 'Magnolia Memorial')
        for text in ('evergreen', 'recipient lane', 'silver bell', 'condolences', 'night violet', '555123'):
            with self.subTest(text=text):
                self.assertIn(eid, [order['entity_id'] for order in self.search(text)['orders']])
        result = self.search('violet')
        self.assertIn('Midnight Violet Bouquet', result['orders'][0]['items_summary'])
        self.assertEqual(result['customers'], [])
        customer_id = self.owner.get(f'/api/order/{eid}').json()['customer_id']
        self.assertEqual(result['orders'][0]['customer_account_key'], f'customer:{customer_id}')
        order_row = next(row for row in self.owner.get('/api/orders', params={'q': 'Avery'}).json()['rows'] if row['entity_id'] == eid)
        self.assertEqual(order_row['customer_account_key'], f'customer:{customer_id}')

    def test_percent_underscore_and_quotes_are_literal_search_text(self):
        marked = self.order(new_customer={'name': '100% Flowers', 'street': 'Unit_A Road'})
        self.order(new_customer={'name': 'Ordinary Buyer', 'street': 'UnitZA Road'})
        for query in ('%', '_'):
            result = self.search(query)
            self.assertEqual([row['entity_id'] for row in result['orders']], [marked])
            self.assertEqual(len(result['customers']), 1)
        self.assertEqual(self.search("' OR 1=1 --")['orders'], [])
        self.assertEqual(self.search('no-such-order')['customers'], [])

    def test_merged_and_explicitly_linked_buyers_are_found_under_primary_profile(self):
        duplicate = self.order(new_customer={'name': 'Former Buyer', 'company': 'Legacy Cedar Services'})
        primary_order = self.order(new_customer={'name': 'Primary Buyer', 'company': 'Primary Cedar Services'})
        guest = self.order(new_customer={})
        with closing(self.main.get_rw()) as db, db:
            duplicate_id = db.execute('SELECT customer_id FROM orders WHERE entity_id=?', (duplicate,)).fetchone()[0]
            primary_id = db.execute('SELECT customer_id FROM orders WHERE entity_id=?', (primary_order,)).fetchone()[0]
            customer_accounts.merge(db, primary_id, duplicate_id)
            customer_accounts.link_order(db, guest, primary_id)
        result = self.search('Legacy Cedar')
        self.assertEqual([row['customer_id'] for row in result['customers']], [primary_id])
        self.assertTrue({duplicate, primary_order, guest} <= {row['entity_id'] for row in result['orders']})
        self.assertTrue(all(row['customer_account_key'] == f'customer:{primary_id}' for row in result['orders']))

    def test_paging_has_independent_counts_and_stable_order(self):
        with closing(self.main.get_rw()) as db, db:
            for i in range(30):
                cid, eid = 1000 + i, 2000 + i
                db.execute("INSERT INTO customers(customer_id,name,company) VALUES (?,?,?)", (cid, f'Paging Buyer {i:02}', 'Paging Company'))
                db.execute("INSERT INTO orders(entity_id,increment_id,customer_id,source,selling_location_id,created_at) VALUES (?,?,?,'clone',1,'2026-11-19 12:00:00')", (eid, f'PAGING-{i:02}', cid))
        first = self.search('Paging')
        second = self.search('Paging', customers_page=2, orders_page=1)
        self.assertEqual((first['customer_results']['total'], first['order_results']['total']), (30, 30))
        self.assertEqual((len(first['customers']), len(second['customers'])), (20, 10))
        self.assertEqual(first['orders'], second['orders'])
        self.assertEqual(first['orders'][0]['entity_id'], 2029)
        self.assertEqual(len(self.search('Paging', orders_page=2)['orders']), 10)
        self.assertEqual(self.search('Paging', orders_page=999)['order_results']['page'], 2)

    def test_card_paging_deduplicates_shared_endings_and_text_matches(self):
        with closing(self.main.get_rw()) as db, db:
            for eid in range(2000, 2025):
                db.execute("""INSERT INTO orders(entity_id,increment_id,source,selling_location_id,created_at)
                              VALUES (?,?,'clone',1,'2026-11-19 12:00:00')""", (eid, f'0035-{eid}'))
                if eid < 2021:
                    db.execute("INSERT INTO imported_order_cards(entity_id,last_four) VALUES(?,'0035')", (eid,))
        first = self.search('0035')
        second = self.search('0035', orders_page=2)
        self.assertEqual(first['order_results']['total'], 25)
        self.assertEqual([r['entity_id'] for r in first['orders'] + second['orders']],
                         list(range(2020, 1999, -1)) + [2024, 2023, 2022, 2021])
        self.assertEqual([r['entity_id'] for r in self.search('card:0035', orders_page=2)['orders']], [2000])
        page = self.owner.get('/api/orders', params={'q': 'card:0035', 'pageSize': 5, 'page': 5}).json()
        self.assertEqual(page['total'], 21)
        self.assertEqual([r['entity_id'] for r in page['rows']], [2000])
        all_matches = self.owner.get('/api/orders/status-selection', params={'q': 'card:0035'}).json()
        self.assertEqual({r['entity_id'] for r in all_matches['rows']}, set(range(2000, 2021)))

    def test_empty_input_validation_role_and_selling_location_are_enforced(self):
        eid = self.order()
        self.assertEqual(self.search('   ')['orders'], [])
        self.assertEqual(self.search('   ')['customers'], [])
        for params in ({'q': 'x' * 121}, {'q': 'buyer', 'orders_page': 'bad'}, {'q': 'buyer', 'customers_page': 0}):
            response = self.owner.get('/api/search', params=params)
            self.assertEqual(response.status_code, 400)
        clock, _, _ = self.pos.add_staff('search-clock', [(1, 'timeclock_only')])
        self.pos.get(clock, '/api/search?q=Avery', 403)
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE orders SET selling_location_id=2 WHERE entity_id=?', (eid,))
        self.assertNotIn(eid, [row['entity_id'] for row in self.search('Avery')['orders']])
        # Customer profiles remain shared across shops, as in the customer directory.
        self.assertEqual(len(self.search('Avery')['customers']), 1)

    def test_voided_items_are_not_used_as_search_evidence(self):
        eid = self.order()
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE order_items SET voided=1 WHERE entity_id=?', (eid,))
        self.assertNotIn(eid, [row['entity_id'] for row in self.search('violet')['orders']])


    def test_structured_contacts_and_saved_addresses_are_searchable(self):
        eid = self.order(recipient_text=None, recipient_lines=["Camellia Hall", "17 Structured Road"])
        with closing(self.main.get_rw()) as db, db:
            cid = db.execute('SELECT customer_id FROM orders WHERE entity_id=?', (eid,)).fetchone()[0]
            db.execute("INSERT INTO addresses(owner_kind,owner_id,street) VALUES ('customer',?,'29 Azalea Drive')", (str(cid),))
            db.execute("INSERT INTO addresses(owner_kind,owner_id,street) VALUES ('order',?,'71 Wisteria Way')", (str(eid),))
        self.pos.post(self.owner, f'/api/order/{eid}/note', {'text': 'Hydrangea requested by the family'})
        for text in ('Camellia', 'Structured Road', 'Wisteria', 'Hydrangea'):
            self.assertIn(eid, [row['entity_id'] for row in self.search(text)['orders']])
        azalea = self.search('Azalea')
        self.assertEqual([row['customer_id'] for row in azalea['customers']], [cid])
        self.assertIn(eid, [row['entity_id'] for row in azalea['orders']])


    def test_customer_history_access_does_not_grant_order_search_access(self):
        self.order()
        bookkeeper, _, _ = self.pos.add_staff('search-bookkeeper', [(1, 'bookkeeper'), (1, 'account_history')])
        result = self.pos.get(bookkeeper, '/api/search?q=Magnolia')
        self.assertEqual(len(result['customers']), 1)
        self.assertFalse(result['can_search_orders'])
        self.assertEqual(result['orders'], [])
        self.assertEqual(result['products'], [])
