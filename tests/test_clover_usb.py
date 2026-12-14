"""Exercise the register, USB queue and ledger with a synthetic paired connector."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from test_retail_register import RegisterFixture


ROOT = '/api/terminal-print'
SALE = ROOT + '/register/clover/sale'


class CloverUsbFixture(RegisterFixture):
    def setUp(self):
        super().setUp()
        self.setup_register()
        profile = self.post(self.owner, '/api/settings/terminal-printers', {'name': 'USB desk'})['terminal_id']
        self.setup_path = ROOT + '/setup/' + profile
        code = self.post(self.owner, self.setup_path, {'action': 'pair'})['code']
        self.agent = self.client()
        token = self.post(self.agent, ROOT + '/device/pair', {'code': code})['token']
        self.auth = {'Authorization': 'Bearer ' + token}
        self.origin = {'Origin': str(self.owner.base_url).rstrip('/')}
        path = Path(self.main.DB).with_name('clover.json')
        path.write_text(json.dumps({
            'environment': 'sandbox', 'database': self.main.DB, 'merchant_id': 'TESTSHOP',
            'registers': {'1/1': 'MINI1'},
            'usb': {'MINI1': {'connector_id': profile, 'remote_app_id': 'test.usb'}},
        }))
        self.enterContext(patch.dict(os.environ, POS_CLOVER_CONFIG=str(path)))
        self.enterContext(patch.object(self.main.clover_cloud, 'exchange',
                                       side_effect=AssertionError('USB must not contact a payment endpoint')))
        self.post(self.owner, '/api/settings', {
            'payment_settings_provider': 'clover', 'credit_card_fee_enabled': '1',
            'credit_card_fee_rate': '3', 'tax_credit_card_fee': '1',
        })
        with self.main.get_rw() as db, db:
            db.execute("INSERT INTO catalog(sku,name,price,stock_status,stock_quantity) "
                       "VALUES('ROSE','Roses',10,'in-stock',2)")
        cart = self.cart(items=[{'sku': 'ROSE', 'name': 'Roses', 'qty': 2, 'price': 10}])
        self.body = self.payload(cart, method='credit_card', card_confirmed=False, clover_terminal=True)

    def sale(self, status=202, **changes):
        response = self.owner.post(SALE, json={**self.body, **changes}, headers=self.origin)
        self.assertEqual(response.status_code, status, response.text)
        if status == 202:
            self.assertEqual(response.json(), {'waiting_for_usb': True})
        return response.json()

    def poll(self):
        response = self.agent.post(ROOT + '/device/poll', json={'printers': [], 'clover_usb': True},
                                   headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['clover']

    def report(self, job, state, status=200, **changes):
        result = {'type': 'clover_usb', 'state': state, 'id': job['id'], 'amount': job['amount'],
                  'payment': 'TESTPAY000001', **changes}
        response = self.agent.post(ROOT + '/device/result', json=result, headers=self.auth)
        self.assertEqual(response.status_code, status, response.text)

    def check_ledger(self, state, hold, stock=2, cards=0):
        with self.main.get_db() as db:
            self.assertEqual(db.execute('SELECT state FROM clover_sales WHERE checkout_key=?',
                                        (self.body['request_key'],)).fetchone()[0], state)
            self.assertEqual(db.execute('SELECT state FROM inventory_reservations WHERE request_key=?',
                                        ('card:' + self.body['request_key'],)).fetchone()[0], hold)
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0], stock)
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE method='credit_card'").fetchone()[0], cards)
            self.assertEqual(db.execute('SELECT count(*) FROM orders WHERE entity_id<>1').fetchone()[0], cards)


class CloverUsbTest(CloverUsbFixture, unittest.TestCase):
    def test_lost_response_and_repeated_recovery_post_once_with_tax_and_fee(self):
        self.sale()
        job = self.poll()
        self.assertEqual((job['action'], job['merchant'], job['serial'], job['raid'], job['amount']),
                         ('sale', 'TESTSHOP', 'MINI1', 'test.usb', 2208))
        self.assertIsNone(self.poll())
        self.check_ledger('pending', 'reserved')
        # Lose the initial reply. Even a very old claimed sale may only be looked up.
        with self.main.get_rw() as db, db:
            db.execute('UPDATE clover_usb_jobs SET created=0, next_check=0')
        self.sale()
        lookup = self.poll()
        self.assertEqual(lookup, dict(job, action='lookup'))
        self.report(lookup, 'pending')
        self.assertIsNone(self.poll())
        self.sale(503, request_key=uuid4().hex)
        self.assertEqual(self.get(self.owner, '/api/register/context')['clover_pending'], self.body)
        with self.main.get_rw() as db, db:
            db.execute('UPDATE clover_usb_jobs SET next_check=0')
        self.assertEqual(self.poll(), lookup)
        self.report(lookup, 'approved')
        self.report(job, 'approved')
        self.report(job, 'declined')
        self.check_ledger('approved', 'reserved')
        receipt = self.sale(200)
        self.assertEqual(self.sale(200), receipt)
        self.assertIsNone(self.poll())
        self.assertIsNone(self.get(self.owner, '/api/register/context')['clover_pending'])
        self.check_ledger('posted', 'consumed', 0, 1)
        with self.main.get_db() as db:
            row = db.execute('SELECT c.provider_id,p.entity_id,p.amount FROM clover_sales c '
                             'JOIN payments p ON c.payment_id=p.id').fetchone()
            self.assertEqual(tuple(row), ('TESTPAY000001', receipt['entity_id'], 22.08))

    def test_decline_and_rejection_release_stock_without_a_charge(self):
        for state, status in [('declined', 402), ('rejected', 409)]:
            with self.subTest(state=state):
                self.body['request_key'] = uuid4().hex
                self.sale()
                job = self.poll()
                self.report(job, state)
                self.report(job, state)
                self.sale(status)
                self.assertIsNone(self.poll())
                self.assertIsNone(self.get(self.owner, '/api/register/context')['clover_pending'])
                self.check_ledger(state, 'released')
        self.body['request_key'] = uuid4().hex
        self.sale()
        self.report(self.poll(), 'approved')
        self.sale(200)
        self.check_ledger('posted', 'consumed', 0, 1)

    def test_unclaimed_sale_expires_without_charging_after_reconnect(self):
        self.sale()
        response = self.agent.post(ROOT + '/device/poll', json={'printers': []}, headers=self.auth)
        self.assertNotIn('clover', response.json())
        with self.main.get_rw() as db, db:
            db.execute('UPDATE clover_usb_jobs SET created=0')
        self.assertIsNone(self.poll())
        self.sale(409)
        self.check_ledger('rejected', 'released')

    def test_unpaired_browser_and_invalid_payment_results_do_not_post(self):
        self.assertEqual(self.owner.post(SALE, json=self.body).status_code, 403)
        self.assertEqual(self.owner.post('/api/register/clover/sale', json=self.body,
                                         headers=self.origin).status_code, 403)
        self.sale()
        job = self.poll()
        for field in [dict(amount=1), dict(amount=True), dict(payment='bad'), dict(id=uuid4().hex)]:
            self.report(job, 'approved', 400, **field)
        self.check_ledger('pending', 'reserved')
        self.report(job, 'approved')
        self.sale(200)
        self.check_ledger('posted', 'consumed', 0, 1)

    def test_pairing_cannot_be_changed_while_the_sale_is_unresolved(self):
        self.sale()
        job = self.poll()
        for action in ('disconnect', 'pair', 'remove'):
            self.post(self.owner, self.setup_path, {'action': action}, 409)
        self.report(job, 'approved')
        self.post(self.owner, self.setup_path, {'action': 'disconnect'}, 409)
        self.sale(200)
        self.post(self.owner, self.setup_path, {'action': 'disconnect'})

    def test_earlier_pair_code_cannot_orphan_a_claimed_payment(self):
        # A second setup browser can have a valid code issued just before checkout.
        other = self.client()
        other.cookies.update(self.owner.cookies)
        code = self.post(other, self.setup_path, {'action': 'pair'})['code']
        self.sale()
        job = self.poll()
        self.post(other, ROOT + '/device/pair', {'code': code}, 409)
        self.report(job, 'approved')
        self.sale(200)
        self.check_ledger('posted', 'consumed', 0, 1)

    def test_concurrent_post_returns_the_original_receipt(self):
        from copy import deepcopy
        self.sale()
        self.report(self.poll(), 'approved')
        create = self.main.create_order_body
        posted = []

        async def finish_before_preview(request, body, **flags):
            # Another request commits the approved checkout just before this preview.
            if flags.get('clover_preview'):
                checkout = {k: v for k, v in flags.items() if k not in ('clover_preview', 'gateway_preflight')}
                posted.append(await create(request, deepcopy(body), clover_sale=True, **checkout))
            return await create(request, body, **flags)

        with patch.object(self.main, 'create_order_body', finish_before_preview):
            receipt = self.sale(200)
        self.assertEqual(receipt['entity_id'], posted[0]['entity_id'])
        self.assertEqual(self.sale(200), receipt)
        self.assertIsNone(self.poll())
        self.check_ledger('posted', 'consumed', 0, 1)
        # A changed cart must never receive the other sale's receipt.
        wrong = self.sale(503, items=[dict(self.body['items'][0], name='Other flowers')])
        self.assertNotIn('receipt_url', wrong)

    def test_a_saved_cash_checkout_cannot_be_replayed_as_a_clover_receipt(self):
        cash = self.payload(method='cash', request_key=self.body['request_key'])
        self.post(self.owner, '/api/register/checkout', cash)
        result = self.sale(409)
        self.assertNotIn('receipt_url', result)
        self.assertIsNone(self.poll())
