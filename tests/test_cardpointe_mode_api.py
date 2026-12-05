import asyncio
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from app import main, gateway_attempts, cardpointe_sandbox_cleanup as modes, cardpointe_settings


class CardPointeModeApiTests(unittest.TestCase):
    def setUp(self):
        temp=self.enterContext(TemporaryDirectory())
        self.path=Path(temp)/'pos.db'
        self.base=Path(temp)/'cardpointe'
        cardpointe_settings.save(self.base,'uat',{'site':'example-uat','merchant_id':'123','username':'user','password':'test'})
        with self.connect() as db:
            gateway_attempts.initialize(db)
            modes.initialize(db)
            db.executescript('''CREATE TABLE gateway_refund_intents(attempt_id TEXT,status TEXT,payment_id INTEGER,amount_cents INTEGER,refund_id INTEGER);
                CREATE TABLE gateway_reversals(attempt_id TEXT,status TEXT,amount_cents INTEGER);
                CREATE TABLE checkout_refunds(id INTEGER,payment_id INTEGER,cents INTEGER);
                CREATE TABLE refunded_order_removals(entity_id INTEGER);
                CREATE TABLE payments(id INTEGER,entity_id INTEGER);''')
        self.enterContext(patch.object(main,'CARDPOINTE_CONFIG',self.base))
        self.enterContext(patch.object(main,'get_rw',side_effect=self.connect))
        self.enterContext(patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)))
        self.enterContext(patch.dict(main.os.environ,{'POS_CARDPOINTE_UAT_PREVIEW':'1','POS_CARDPOINTE_UAT_SUBMIT':'1'}))
        self.request=SimpleNamespace(url=SimpleNamespace(scheme='https'),headers={'origin':'https://pos.example'},base_url='https://pos.example/')

    def connect(self):
        return sqlite3.connect(self.path)

    def change(self,environment):
        with patch.object(main,'json_object',new=AsyncMock(return_value={'environment':environment})):
            return asyncio.run(main.cardpointe_mode_save(self.request))

    def test_closed_build_gate_blocks_sandbox(self):
        with patch.object(main,'CARDPOINTE_SANDBOX_LEDGER_READY',False):
            self.assertEqual(self.change('uat').status_code,409)
        with self.connect() as db:
            self.assertEqual(modes.mode(db),'production')

    def test_switch_back_requires_resolved_sandbox_charge(self):
        with patch.object(main,'CARDPOINTE_SANDBOX_LEDGER_READY',True):
            self.assertEqual(json.loads(self.change('uat').body)['environment'],'uat')
            with self.connect() as db:
                gateway_attempts.prepare(db,checkout_key='checkout-test-0001',provider='cardpointe',
                    merchant='123',environment='uat',amount_cents=100,actor='1',context_hash='a'*64)
            self.assertEqual(self.change('production').status_code,409)
            with self.connect() as db:
                self.assertEqual(modes.mode(db),'uat')
