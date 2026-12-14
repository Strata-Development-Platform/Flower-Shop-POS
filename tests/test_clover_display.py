"""Branding travels only to an eligible idle Flex or Mini, never inside a payment."""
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

    def network(self, local=False):
        self.config.pop('usb', None)
        self.token_path = self.path.with_name('test-clover-display-token')
        self.token_path.write_text('TEST-ONLY')
        self.config.update(token_file=str(self.token_path), registers={'1/1': 'FLEX1'}, idle_displays=['FLEX1'])
        if local:
            self.config['local_network'] = {'FLEX1': {'host':'device.example.test','ca_file':'test-ca'}}
        self.path.write_text(json.dumps(self.config))
        self.connect = self.enterContext(patch('app.clover_cloud.http.client.HTTPSConnection'))
        self.tls = self.enterContext(patch('app.clover_cloud.ssl.create_default_context'))
        self.conn = self.connect.return_value
        self.conn.getresponse.return_value.status = 200
        self.conn.getresponse.return_value.read.return_value = b'{"status":"IDLE"}'

    def idle(self, expected=200, origin=None):
        response = self.owner.post('/api/register/clover/idle', json={'serial':'OTHER', 'action':'FORBIDDEN'},
             headers={'Origin':origin or str(self.owner.base_url).rstrip('/')})
        self.assertEqual(response.status_code, expected, response.text)
        return response.json().get('display')

    def test_cloud_and_local_use_nonblocking_activity_for_assigned_terminal_only(self):
        for local in (False, True):
            with self.subTest(local=local):
                self.network(local)
                context = self.get(self.owner,'/api/register/context')
                self.assertTrue(context['clover_idle'])
                self.connect.assert_not_called()
                self.assertEqual(self.idle(),'started')
                self.assertEqual(self.conn.request.call_count,2)
                status, launch = self.conn.request.call_args_list
                self.assertEqual(status.args, ('GET','/connect/v1/device/status'))
                self.assertEqual(launch.args[:2], ('POST','/connect/v1/device/custom/activity'))
                for headers in [status.kwargs['headers'], launch.args[3]]:
                    self.assertEqual(headers['X-Clover-Device-Id'], 'FLEX1')
                    self.assertEqual(headers['X-POS-Id'], 'POS-1-1')
                    self.assertEqual(headers['Authorization'],'Bearer TEST-ONLY')
                    self.assertNotIn('Idempotency-Key', headers)
                body=json.loads(launch.args[2])
                self.assertEqual(set(body),{'action','payload','block'})
                self.assertIs(body['block'],False)
                self.assertEqual(body['action'],'com.stratadevplatform.flowershop.display.IDLE')
                self.assertEqual(json.loads(body['payload']),{'name':'Rose & Fern Florist','logo':''})
                if local:
                    self.tls.assert_called_with(cafile='test-ca')
                    self.connect.assert_called_with('device.example.test',12346,context=self.tls.return_value,timeout=5)
                else:
                    self.connect.assert_called_with('apisandbox.dev.clover.com',timeout=5)
                    self.tls.assert_not_called()

    def test_unknown_busy_timeout_and_rejected_status_never_interrupt_customer(self):
        self.network()
        reply = self.conn.getresponse.return_value
        for status, payload, result in [(200,b'{"status":"BUSY"}','busy'),
                (200,b'{"status":"WAITING_FOR_CUSTOMER"}','busy'),(200,b'{"status":"UNKNOWN"}','unavailable'),
                (200,b'bad','unavailable'),(401,b'{"status":"IDLE"}','unavailable')]:
            self.conn.reset_mock()
            reply.status, reply.read.return_value = status, payload
            self.assertEqual(self.idle(),result)
            self.conn.request.assert_called_once()
            self.assertEqual(self.conn.request.call_args.args[0],'GET')
        self.conn.request.side_effect = TimeoutError('device unavailable')
        self.assertEqual(self.idle(),'unavailable')

    def test_network_opt_in_authentication_and_assignment(self):
        self.network()
        self.idle(403,origin='https://other.test')
        for changes in [dict(idle_displays=[]),dict(idle_displays='FLEX1'),
                        dict(registers={'1/1':'FLEX1','1/2':'FLEX1'})]:
            self.path.write_text(json.dumps({**self.config,**changes}))
            self.assertFalse(self.get(self.owner,'/api/register/context')['clover_idle'])
            self.assertEqual(self.idle(),'off')
        self.path.write_text(json.dumps(self.config))
        self.connect.assert_not_called()
        self.token_path.unlink()
        self.assertEqual(self.idle(),'unavailable')
        self.connect.assert_not_called()

    def test_checkout_starting_during_status_probe_prevents_launch(self):
        self.network()
        def start_payment(_size):
            with self.main.get_rw() as db, db:
                self.main.clover_cloud.schema(db)
                db.execute("""INSERT INTO clover_sales(checkout_key,external_id,actor,location,register,environment,
                    merchant,device,host,digest,cents,draft,state) VALUES ('abc','def',1,1,1,
                    'sandbox','TESTSHOP','FLEX1','','hash',500,'{}','pending')""")
            return b'{"status":"IDLE"}'
        self.conn.getresponse.return_value.read.side_effect = start_payment
        self.assertEqual(self.idle(),'off')
        self.assertEqual(self.idle(),'off')
        with self.main.get_rw() as db, db:
            db.execute("UPDATE clover_sales SET state='approved'")
        self.assertEqual(self.idle(),'off')
        self.conn.request.assert_called_once()
        with self.main.get_rw() as db, db:
            db.execute("UPDATE clover_sales SET state='posted'")
        self.conn.getresponse.return_value.read.side_effect = None
        self.assertEqual(self.idle(),'started')
