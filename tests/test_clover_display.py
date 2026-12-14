"""Branding travels only to an eligible idle Mini, never inside a payment."""
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

import test_retail_register as retail
from app import shop_branding

ROOT = '/api/terminal-print'


class CloverDisplayTest(unittest.TestCase):
    client = retail.RetailRegisterTest.client
    post = retail.RetailRegisterTest.post
    get = retail.RetailRegisterTest.get
    sign_in_temporary = retail.RetailRegisterTest.sign_in_temporary
    change_temporary_password = retail.RetailRegisterTest.change_temporary_password

    def setUp(self):
        retail.RetailRegisterTest.setUp(self)
        self.post(self.owner, '/api/staff/register', {'register_id': 1})
        self.post(self.owner, '/api/settings', {'payment_settings_provider': 'clover',
                                               'shop_name': 'Rose & Fern Florist'})
        self.agent = self.client()
        profile = self.post(self.owner, '/api/settings/terminal-printers', {'name': 'Desk'})['terminal_id']
        code = self.post(self.owner, ROOT + '/setup/' + profile, {'action': 'pair'})['code']
        self.token = self.post(self.agent, ROOT + '/device/pair', {'code': code})['token']
        self.path = Path(self.main.DB).with_name('clover-display.json')
        self.config = {
            'environment': 'sandbox', 'database': self.main.DB, 'merchant_id': 'TESTSHOP',
            'registers': {'1/1': 'MINI1'}, 'usb': {'MINI1': {
                'connector_id': profile, 'remote_app_id': 'test.display', 'idle_display': True}},
        }
        self.enterContext(patch.dict(os.environ, POS_CLOVER_CONFIG=str(self.path)))

    def poll(self, **changes):
        self.path.write_text(json.dumps(self.config))
        response = self.agent.post(ROOT + '/device/poll',
            json={'printers': [], 'clover_usb': True, 'clover_idle': True, **changes},
            headers={'Authorization': 'Bearer ' + self.token})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_idle_sends_only_name_and_bounded_logo_to_the_activity(self):
        data = BytesIO()
        Image.new('RGBA', (1600, 900), (37, 85, 53, 200)).save(data, 'PNG')
        with self.main.get_rw() as db, db:
            shop_branding.save_logo(db, 'image/png', data.getvalue())
        idle = self.poll()['idle']
        self.assertEqual((idle['merchant'], idle['serial'], idle['register']), ('TESTSHOP', 'MINI1', '1'))
        brand = json.loads(idle['payload'])
        self.assertEqual(set(brand), {'logo', 'name'})
        self.assertEqual(brand['name'], 'Rose & Fern Florist')
        self.assertLessEqual(len(brand['logo']), 32768)
        with Image.open(BytesIO(base64.b64decode(brand['logo']))) as image:
            self.assertEqual(image.size, (600, 338))
            self.assertEqual(image.format, 'WEBP')
            self.assertEqual(image.getpixel((10, 10))[3], 200)

    def test_missing_or_unreadable_logo_uses_name_only(self):
        expected = {'name': 'Rose & Fern Florist', 'logo': ''}
        self.assertEqual(json.loads(self.poll()['idle']['payload']), expected)
        with self.main.get_rw() as db, db:
            shop_branding.save_logo(db, 'image/png', b'bad')
        self.assertEqual(json.loads(self.poll()['idle']['payload']), expected)

    def test_opt_in_assignment_and_processor_must_match(self):
        self.assertNotIn('idle', self.poll(clover_idle=False))
        self.assertNotIn('idle', self.poll(clover_usb=False))
        usb = self.config['usb']['MINI1']
        with patch.dict(usb, idle_display=False):
            self.assertIsNone(self.poll()['idle'])
        with patch.dict(usb, connector_id=str(uuid4())):
            self.assertIsNone(self.poll()['idle'])
        with patch.dict(self.config, database='other.sqlite'):
            self.assertIsNone(self.poll()['idle'])
        with patch.dict(self.config['registers'], {'1/2': 'MINI1'}):
            self.assertIsNone(self.poll()['idle'])
        self.post(self.owner, '/api/settings', {'payment_settings_provider': 'external'})
        self.assertIsNone(self.poll()['idle'])

    def test_payment_has_priority_until_the_register_finishes_posting(self):
        self.assertIsNotNone(self.poll()['idle'])
        cart = retail.RetailRegisterTest.cart(self)
        body = retail.RetailRegisterTest.payload(self, cart, method='credit_card', card_confirmed=False)
        def checkout():
            return self.owner.post(ROOT + '/register/clover/sale', json=body,
                                   headers={'Origin': str(self.owner.base_url).rstrip('/')})
        self.assertEqual(checkout().status_code, 202)
        active = self.poll()
        self.assertNotIn('idle', active)
        job = active['clover']
        self.assertEqual(job['action'], 'sale')
        self.assertNotIn('payload', job)
        self.assertTrue(self.poll()['payment_pending'])
        result = self.agent.post(ROOT + '/device/result',
            headers={'Authorization': 'Bearer ' + self.token},
            json={'type': 'clover_usb', 'id': job['id'], 'state': 'approved',
                  'amount': job['amount'], 'payment': 'TESTPAY000001'})
        self.assertEqual(result.status_code, 200)
        self.assertTrue(self.poll()['payment_pending'])
        self.assertEqual(checkout().status_code, 200)
        self.assertIsNotNone(self.poll()['idle'])
