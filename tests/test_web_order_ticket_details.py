"""Website product recipes belong on production tickets, not sales copy."""
from contextlib import closing
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from PIL import Image

from app import fsn_orders, fsn_reference, order_prints, order_ticket
import test_fsn_reference as fixtures
import test_printing as print_fixtures
from test_fsn_orders import incoming


class WebsiteTicketDetailsTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.FsnReferenceTest('runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.pos, self.main, self.owner = self.fixture.pos, self.fixture.main, self.fixture.owner
        self.marketing = 'MARKETING ONLY: Celebrate every occasion with an unforgettable expression of joy. ' * 12
        self.recipe = 'Low glass bowl\n6 roses\n4 stems of stock\nLeatherleaf & <greens>'

    def accept(self):
        return self.fixture.accept(products=[
            {'name': 'Garden Roses', 'description': self.marketing, 'price': '80.00',
             'fsnProductData': fixtures.product(name='Garden Roses', description=self.marketing, recipe=self.recipe)},
            {'name': 'Box of chocolates', 'description': 'Premium', 'price': '20.00'},
        ])

    def test_website_ticket_keeps_name_option_recipe_and_omits_marketing(self):
        eid = self.accept()
        order = self.fixture.get(eid)
        self.assertEqual([(line['name'], line['variant']) for line in order['items']],
                         [('Garden Roses', ''), ('Box of chocolates', 'Premium')])
        self.assertEqual(order['items'][0]['recipe'], self.recipe)
        with closing(self.main.get_db()) as db:
            saved = db.execute('SELECT name,variant,recipe FROM order_items WHERE entity_id=? ORDER BY line_no', (eid,)).fetchall()
            self.assertEqual(saved[0]['variant'], '')
            self.assertEqual(saved[0]['recipe'], self.recipe)
        ticket = self.owner.get(f'/print/{eid}/ticket?format=current')
        self.assertEqual(ticket.status_code, 200)
        self.assertIn('Garden Roses', ticket.text)
        self.assertIn('Premium', ticket.text)
        self.assertIn('6 roses\n4 stems of stock', ticket.text)
        self.assertIn('&lt;greens&gt;', ticket.text)
        self.assertNotIn('MARKETING ONLY', ticket.text)
        for panel in ('enclosure', 'driver', 'address', 'acknowledgment'):
            fragment = ticket.text.split(f'class="panel {panel}"', 1)[1].split('</section>', 1)[0]
            self.assertNotIn('6 roses', fragment)
        invoice = self.owner.get(f'/print/{eid}/invoice?format=current')
        workorder = self.owner.get(f'/print/{eid}/workorder?format=current')
        self.assertEqual((invoice.status_code, workorder.status_code), (200, 200))
        self.assertNotIn('6 roses', invoice.text)
        self.assertNotIn('MARKETING ONLY', invoice.text)
        self.assertIn('6 roses', workorder.text)

    def test_older_unchanged_web_ticket_is_compact_without_rewriting_history(self):
        eid = self.accept()
        with closing(self.main.get_rw()) as db, db:
            db.execute('UPDATE order_items SET variant=?,recipe=\'\' WHERE entity_id=? AND line_no=1', (self.marketing.strip(), eid))
            before = [tuple(row) for row in db.execute('SELECT * FROM order_items WHERE entity_id=?', (eid,))]
        self.assertEqual(self.fixture.get(eid)['items'][0]['variant'], '')
        self.assertNotIn('MARKETING ONLY', self.owner.get(f'/print/{eid}/ticket?format=current').text)
        with closing(self.main.get_rw()) as db, db:
            self.assertEqual(before, [tuple(row) for row in db.execute('SELECT * FROM order_items WHERE entity_id=?', (eid,))])
            db.execute("UPDATE order_items SET variant='Staff-selected vase' WHERE entity_id=? AND line_no=1", (eid,))
        self.assertEqual(self.fixture.get(eid)['items'][0]['variant'], 'Staff-selected vase')

    def test_wire_custom_instructions_and_missing_options_are_not_guessed(self):
        item = {'name': 'Custom flowers', 'description': 'Use purple flowers and a low bowl', 'price_cents': 9000}
        self.assertEqual(fsn_orders.ticket_product(item)['variant'], item['description'])
        self.assertEqual(fsn_orders.ticket_product(item, website=True)['variant'], '')
        self.assertEqual(fsn_orders.ticket_product(item, website=True)['recipe'], '')
        item['product'] = fsn_reference.product_data(fixtures.product(prices={'1': '90', '2': '90', '3': '90'}))
        self.assertEqual(fsn_orders.ticket_product(item, website=True)['variant'], '')

    def test_pending_photo_is_protected_read_only_and_survives_acceptance(self):
        flow = self.fixture.fixture
        flow.queue['777'] = incoming('777', type='W', products=[
            {'name': 'Garden Roses', 'description': self.marketing, 'price': '90.00',
             'fsnProductData': fixtures.product(recipe=self.recipe)}])
        flow.discover()
        route = '/api/fsn/orders/777/reference-image/0?environment=production'
        image = BytesIO()
        Image.new('RGB', (9, 9), '#ba6').save(image, format='PNG')
        content = image.getvalue()
        before = self.fixture.financial_snapshot()
        calls = len(flow.calls)
        with patch.object(fsn_reference, 'download_image', return_value=('image/png', content)) as download:
            for _ in range(2):
                response = self.owner.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, content)
                self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
            self.assertEqual(download.call_count, 1)
        self.assertEqual(before, self.fixture.financial_snapshot())
        self.assertEqual(len(flow.calls), calls)
        with closing(self.main.get_rw()) as db, db:
            self.assertIsNone(db.execute("SELECT entity_id FROM fsn_orders WHERE order_id='777'").fetchone()[0])
            db.execute("UPDATE fsn_orders SET location_id=1 WHERE order_id='777'")
        other, _, _ = self.pos.add_staff('photo-other', [(self.pos.branch, 'sales')])
        driver, _, _ = self.pos.add_staff('photo-driver', [(1, 'driver')])
        self.assertEqual(other.get(route).status_code, 404)
        self.assertEqual(driver.get(route).status_code, 403)
        self.assertEqual(self.owner.get(route.replace('production', 'development')).status_code, 404)
        self.assertEqual(self.owner.get(route.replace('/0?', '/-1?')).status_code, 404)
        flow.decide('777')
        fsn_orders.tick(self.main)
        with closing(self.main.get_db()) as db:
            eid = db.execute("SELECT entity_id FROM fsn_orders WHERE order_id='777'").fetchone()[0]
            self.assertEqual(db.execute('SELECT count(*) FROM fsn_product_images WHERE entity_id=?', (eid,)).fetchone()[0], 1)
        self.pos.post(self.owner, '/api/settings', {'fsn_enabled': False})
        with patch.object(fsn_reference, 'download_image', side_effect=AssertionError('Use saved original photo')):
            response = self.owner.get(f'/api/order/{eid}/fsn-reference/image/1')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, content)

    def test_recipe_markup_is_escaped_in_shop_prints(self):
        item = {'name': 'Roses', 'variant': 'Premium', 'recipe': '<script>bad()</script>\n6 roses', 'qty': 1}
        shop = order_ticket.item_row(item)
        work = order_prints.item_table([item], False)
        invoice = order_prints.item_table([item], True)
        for html in (shop, work):
            self.assertIn('&lt;script&gt;bad()&lt;/script&gt;', html)
            self.assertNotIn('<script>', html)
        self.assertNotIn('bad()', invoice)
        fixture = print_fixtures.PrintingTest('runTest')
        fixture.setUp()
        order = {**fixture.order, 'items': [item],
                 'financial': {**fixture.order['financial'], 'kind': 'Cancelled'}}
        self.assertNotIn('bad()', order_prints.render(order, fixture.settings, 'invoice', email_copy=True))
        self.assertIn('&lt;script&gt;bad()&lt;/script&gt;',
                      order_prints.render(order, fixture.settings, 'workorder'))


if __name__ == '__main__':
    unittest.main()
