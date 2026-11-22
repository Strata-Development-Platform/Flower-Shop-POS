"""FSN enrichment must preserve designer references and never change the ledger."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from PIL import Image

from app import backup_restore, fsn, fsn_orders, fsn_reference
import test_fsn_orders as fixtures
from test_fsn_orders import incoming


def product(**changes):
    return {'id': 'va6809', 'name': 'Sunny arrangement', 'description': 'Bright seasonal flowers',
            'recipe': 'Ginger vase\r\n2 yellow lilies\n4 orange roses',
            'imageUrl': 'https://cdn.atwilltech.com/flowerdatabase/v/VA6809LG.jpg',
            'prices': {'1': '80', '2': '90', '3': '100'}, **changes}


class FsnReferenceTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.FsnOrdersTest('runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.pos, self.main, self.owner = self.fixture.pos, self.fixture.main, self.fixture.owner
        self.provider = {}
        self.lookup = product()
        self.enterContext(patch.object(fsn, 'call_fsn', side_effect=self.vendor))

    def vendor(self, environment, operation, parameters, **kwargs):
        if operation in (fsn_orders.GET_ORDER, fsn_reference.PRODUCT):
            self.fixture.calls.append((environment, operation, {k: v for k, v in parameters.items() if k != '__token'}))
            return {'order': self.provider} if operation == fsn_orders.GET_ORDER else {'product': self.lookup}
        return self.fixture.vendor(environment, operation, parameters, **kwargs)

    def accept(self, **changes):
        defaults = dict(type='W',
            consumer={'name': 'Web Buyer', 'phone': '8035550111', 'dayPhone': '8035550222'}, orderSplit='80',
            products=[{'name': 'Sunny flowers', 'description': 'For the reception', 'price': '90.00', 'fsnProductData': product()}],
            )
        self.fixture.queue['777'] = incoming('777', **{**defaults, **changes})
        self.provider = dict(self.fixture.queue['777'])
        self.fixture.discover()
        self.fixture.decide('777')
        fsn_orders.tick(self.main)
        with closing(self.main.get_db()) as db:
            return db.execute("SELECT entity_id FROM fsn_orders WHERE order_id='777'").fetchone()[0]

    def get(self, eid):
        return self.pos.get(self.owner, f'/api/order/{eid}')

    def refresh(self, eid, status=200, client=None):
        return self.pos.post(client or self.owner, f'/api/order/{eid}/fsn-reference/refresh', {}, status)

    def financial_snapshot(self):
        with closing(self.main.get_db()) as db:
            return {name: [tuple(r) for r in db.execute('SELECT * FROM ' + name)]
                    for name in ('orders', 'order_items', 'payments', 'invoice_collections', 'fsn_settlements')}

    def test_incoming_keeps_safe_product_recipe_phone_and_split(self):
        eid = self.accept(creditCard=None)
        ref = self.get(eid)['fsn_reference']
        self.assertEqual(ref['alternate_phone'], '8035550222')
        self.assertEqual(ref['split_percent'], '80')
        self.assertEqual(ref['products'][0]['product']['recipe'], product()['recipe'])
        self.assertEqual(ref['products'][0]['price_cents'], 9000)
        self.assertIsNone(ref['checked_at'])
        hostile = incoming('1', creditCard={'ccNumber': 'DO_NOT_KEEP', 'vCode': 'SECRET'},
            products=[{'name': 'Safe', 'fsnProductData': {**product(), 'rawCard': 'SECRET', 'imageUrl': 'http://127.0.0.1/private'}}])
        safe = json.dumps(fsn_orders.order_details(hostile))
        self.assertNotIn('SECRET', safe)
        self.assertNotIn('127.0.0.1', safe)
        self.assertTrue(fsn_orders.order_details(hostile)['requires_external_payment'])

    def test_refresh_preserves_amounts_original_recipe_and_does_not_confirm_delivery(self):
        eid = self.accept()
        before = self.financial_snapshot()
        self.provider.update(status='Cancelled', orderValue='120.00', payOut='96.00', charge='24.00',
            dateCompleted='2026-11-21', orderSplit='85', filler={'local': '8035550333', 'contact': 'Filling shop'})
        self.provider['products'][0]['fsnProductData'] = product(recipe='NEW CATALOG RECIPE')
        self.fixture.calls.clear()
        ref = self.refresh(eid)
        self.assertEqual(ref['status'], 'Cancelled')
        self.assertEqual(ref['payout_cents'], 9600)
        self.assertEqual(ref['original_payout_cents'], 8000)
        self.assertEqual(ref['filler']['phone'], '8035550333')
        self.assertEqual(ref['completed_on'], '2026-11-21')
        self.assertEqual(ref['products'][0]['product']['recipe'], product()['recipe'])
        self.assertEqual(before, self.financial_snapshot())
        self.assertEqual([c[1] for c in self.fixture.calls], [fsn_orders.GET_ORDER])
        ledger = self.pos.get(self.owner, '/api/accounting/wire-ledger')['rows'][0]
        self.assertEqual((ledger['payout_cents'], ledger['remaining_cents'], ledger['split_percent']), (8000, 8000, '80'))
        self.assertEqual(ledger['provider_reference']['split_percent'], '85')

    def test_missing_embedded_recipe_uses_exact_product_lookup_and_keeps_missing_data_honest(self):
        eid = self.accept(products=[{'name': 'Sunny flowers', 'description': 'Reception', 'price': '90.00', 'fsnProductData': {'id': 'va6809'}}])
        self.fixture.calls.clear()
        ref = self.refresh(eid)
        self.assertEqual(ref['products'][0]['product']['recipe'], product()['recipe'])
        self.assertEqual(self.fixture.calls[-1][1:], (fsn_reference.PRODUCT, {'productId': 'va6809'}))
        # No fallback search or invented product identifier for a custom arrangement.
        self.lookup = None
        self.provider['products'] = [{'name': 'Custom', 'description': 'Designer choice', 'price': '90.00'}]
        self.refresh(eid)
        self.assertEqual(self.get(eid)['fsn_reference']['products'][0]['product']['id'], 'va6809')

    def test_legacy_reference_mismatch_disabled_environment_and_permissions(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET channel_suffix='FSN-Web',fsn_number='888',fsn_id='888' WHERE entity_id=1")
        self.provider = incoming('888', type='W')
        ref = self.refresh(1)
        self.assertEqual(ref['order_id'], '888')
        self.provider = incoming('999')
        self.refresh(1, 502)
        self.assertEqual(self.get(1)['fsn_reference']['order_id'], '888')
        self.pos.post(self.owner, '/api/settings', {'fsn_environment': 'development'})
        self.fixture.calls.clear()
        self.refresh(1, 409)
        self.assertEqual(self.fixture.calls, [])
        cashier, _, _ = self.pos.add_staff('reference-sales', [(1, 'sales')])
        driver, _, _ = self.pos.add_staff('reference-driver', [(1, 'driver')])
        other, _, _ = self.pos.add_staff('reference-other', [(self.pos.branch, 'sales')])
        for client in (driver, other):
            self.refresh(1, 403, client)
            self.pos.get(client, '/api/order/1/fsn-reference/image/1', 403)
        self.pos.post(self.owner, '/api/settings', {'fsn_environment': 'production'})
        self.provider = incoming('888')
        self.refresh(1, client=cashier)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET fsn_id='889' WHERE entity_id=1")
        self.assertIsNone(self.get(1)['fsn_reference'])
        self.refresh(1, 404)

    def test_photo_and_metadata_survive_backup_and_disabled_connection(self):
        eid = self.accept()
        data = BytesIO(); Image.new('RGB', (8, 8), '#eac').save(data, format='PNG')
        route = f'/api/order/{eid}/fsn-reference/image/1'
        with patch.object(fsn_reference, 'download_image', return_value=('image/png', data.getvalue())) as download:
            response = self.owner.get(route)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, data.getvalue())
            self.assertEqual(response.headers['x-content-type-options'], 'nosniff')
            self.assertEqual(self.owner.get(route).content, data.getvalue())
            self.assertEqual(download.call_count, 1)
        self.assertEqual(self.get(eid)['fsn_reference']['alternate_phone'], '8035550222')
        self.assertIsNone(self.get(eid)['fsn_reference']['checked_at'])
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path('src/schema_reference.sql').read_text())
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); target = root / 'records.zip'
            with closing(self.main.get_db()) as db:
                backup_restore.create(db, target, ['records'], root, root, root, root/'missing.css')
            with ZipFile(target) as archive:
                manifest = backup_restore.read_manifest(archive)
                for table in fsn_reference.SCHEMA:
                    self.assertIn(table, manifest['categories']['records']['tables'])
                with closing(self.main.get_rw()) as db, db:
                    db.execute('DELETE FROM fsn_product_images');db.execute('DELETE FROM fsn_order_references')
                    backup_restore.restore(db, archive, manifest, ['records'], self.main.audit, 'FSN reference restore')
        self.assertEqual(self.owner.post('/login', data={'username':'admin','password':'owner password long'}).status_code, 303)
        self.pos.post(self.owner, '/api/settings', {'fsn_enabled': False})
        with patch.object(fsn_reference, 'download_image', side_effect=AssertionError('Must use cached image')):
            self.assertEqual(self.owner.get(route).content, data.getvalue())
        self.assertEqual(self.get(eid)['fsn_reference']['products'][0]['product']['recipe'], product()['recipe'])

    def test_photo_fetch_allows_only_fsn_cdn_and_checks_bytes_and_redirects(self):
        for url in ['http://cdn.atwilltech.com/a.jpg', 'https://127.0.0.1/a', 'https://cdn.atwilltech.com.evil.test/a',
                    'https://user@cdn.atwilltech.com/a', 'https://cdn.atwilltech.com:444/a', 'data:image/png;base64,AA',
                    'https://cdn.atwilltech.com/a\r\nHeader: x']:
            self.assertEqual(fsn_reference.image_url(url), '')
        with patch.object(fsn_reference, 'HTTPSConnection') as connection:
            connection.return_value.getresponse.return_value.status = 302
            with self.assertRaises(ValueError): fsn_reference.download_image(product()['imageUrl'])
            connection.assert_called_once_with('cdn.atwilltech.com', timeout=10)
        with patch.object(fsn_reference, 'HTTPSConnection') as connection:
            reply = connection.return_value.getresponse.return_value
            reply.status = 200;reply.read.return_value = b'<svg onload="alert(1)"></svg>'
            with self.assertRaises(ValueError): fsn_reference.download_image(product()['imageUrl'])

    def test_custom_arrangement_does_not_guess_a_catalog_product(self):
        eid = self.accept(products=[{'name': 'Custom arrangement', 'description': 'Designer choice', 'price': '90.00'}])
        self.fixture.calls.clear()
        ref = self.refresh(eid)
        self.assertNotIn('product', ref['products'][0])
        self.assertEqual([call[1] for call in self.fixture.calls], [fsn_orders.GET_ORDER])

    def test_product_lookup_cannot_attach_a_different_products_recipe(self):
        eid = self.accept(products=[{'name': 'Sunny flowers', 'description': 'Reception', 'price': '90.00', 'fsnProductData': {'id': 'va6809'}}])
        self.lookup = product(id='different-product', recipe='Wrong arrangement recipe')
        ref = self.refresh(eid)
        self.assertEqual(ref['products'][0]['product']['id'], 'va6809')
        self.assertEqual(ref['products'][0]['product']['recipe'], '')

    def test_concurrent_refresh_does_not_overwrite_a_newer_provider_snapshot(self):
        eid = self.accept()
        def concurrent(environment, operation, parameters, **kwargs):
            self.assertEqual(operation, fsn_orders.GET_ORDER)
            details = fsn_orders.order_details({**self.provider, 'status': 'Problem'})
            with closing(self.main.get_rw()) as db, db:
                db.execute('INSERT INTO fsn_order_references VALUES(?,?,?,?,?,?)',
                    (eid, 'production', '777', json.dumps(details), json.dumps(details['items']), '2026-11-22T08:00:00Z'))
            return {'order': self.provider}
        with patch.object(fsn, 'call_fsn', side_effect=concurrent):
            self.refresh(eid, 409)
        self.assertEqual(self.get(eid)['fsn_reference']['status'], 'Problem')

    def test_environment_change_before_client_creation_cannot_cross_shop_environments(self):
        eid = self.accept()
        self.fixture.calls.clear()
        with patch.object(fsn.Client, 'from_environment', return_value=fsn.Client('development', 'fixture-dev', self.main.get_db)):
            self.refresh(eid, 409)
        self.assertEqual(self.fixture.calls, [])
