import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from app import order_payment_type


class CardCorrectionGuardTests(unittest.TestCase):
    def invoke(self,mode,enabled=False,external=False,confirmed=False):
        pos=SimpleNamespace(get_rw=lambda:sqlite3.connect(':memory:'),
            order_removal=SimpleNamespace(pending=lambda *_:False),
            cardpointe_environment=lambda:mode,cardpointe_production_enabled=lambda:enabled,
            cardpointe_activation_status=lambda:{'allow_external':external})
        view={'blocked':None,'digest':'reviewed','can_mark_paid':True,'cod':False,'due_cents':1000}
        body={'reason':'Test','mark_paid':True,'method':'credit_card','digest':'reviewed',
              'external_card_confirmed':confirmed}
        with patch.object(order_payment_type,'snapshot',return_value=({},[],view)), \
             patch.object(order_payment_type.payment_types,'checkout_method',return_value='credit_card'), \
             patch.object(order_payment_type.payment_types,'check_number',return_value=None):
            return order_payment_type.correct(pos,1,body)

    def test_sandbox_requires_verified_checkout(self):
        result=self.invoke('uat')
        self.assertEqual(result.status_code,409)
        self.assertIn('verified sandbox',json.loads(result.body)['error'])

    def test_production_rejects_unpermitted_external_card(self):
        for external,confirmed in ((False,False),(False,True),(True,False)):
            with self.subTest(external=external,confirmed=confirmed):
                self.assertEqual(self.invoke('production',True,external,confirmed).status_code,409)
