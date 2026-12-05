import asyncio
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
from app import gateway_attempts, gateway_sandbox_ledger


class SandboxOrderTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.path = Path(temp) / 'test.db'
        with self.connect() as db:
            gateway_attempts.initialize(db)
        self.gateway = Mock(merchant_id='123', base='https://example-uat.cardconnect.com/cardconnect/rest/')
        self.gateway.authorize.side_effect = lambda **kwargs: {'merchid': '123', 'retref': '123456789012'}
        self.gateway.inquire.side_effect = lambda ref: {'merchid': '123', 'retref': ref,
            'orderid': self.gateway.authorize.call_args.kwargs['order_id'], 'respstat': 'A',
            'amount': '10.00', 'setlstat': 'Queued for Capture'}
        self.pos = SimpleNamespace(get_db=self.connect, get_rw=self.connect,
            cardpointe_sandbox_ledger_enabled=lambda: True, create_order_body=self.create_order)
        self.body = {'request_key': 'sandbox-order-001', 'payment': {'method': 'credit_card'}}
        self.posted = False

    def connect(self):
        return sqlite3.connect(self.path)

    async def create_order(self, request, body, **options):
        if options.get('gateway_preflight'):
            return {'ok': True, 'charged': False, 'saved': False, 'checkout_key': body['request_key'],
                    'amount_cents': 1000, 'context_hash': 'a'*64}
        self.assertEqual(options['gateway_environment'], 'uat')
        with self.connect() as db:
            row = gateway_attempts.post(db, options['approved_gateway_attempt'], ledger_writer=lambda *_: 'payments:1')
        self.posted = True
        return {'ok': True, 'attempt': row['id']}

    def checkout(self):
        return asyncio.run(gateway_sandbox_ledger.complete_order(self.pos, None, self.body,
            gateway=self.gateway, actor='7', token='9000000000000000', expiry='1230'))

    def test_sandbox_approval_posts_once_and_retry_does_not_charge(self):
        first = self.checkout()
        self.assertTrue(first['ok'])
        self.assertEqual(self.checkout(), first)
        self.gateway.authorize.assert_called_once()

    def test_wrong_server_or_closed_gate_never_charges(self):
        self.gateway.base = 'https://example.cardconnect.com/cardconnect/rest/'
        self.assertEqual(self.checkout().status_code, 409)
        self.gateway.base = 'https://example-uat.cardconnect.com/cardconnect/rest/'
        self.pos.cardpointe_sandbox_ledger_enabled = lambda: False
        self.assertEqual(self.checkout().status_code, 403)
        self.gateway.authorize.assert_not_called()
