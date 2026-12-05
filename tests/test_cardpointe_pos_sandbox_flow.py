"""Exercise sandbox checkout, refund, removal and environment transition together."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4
from test_retail_register import RetailRegisterTest
from app import cardpointe_settings


class SandboxPosFlow(RetailRegisterTest):
    def test_checkout_refund_remove_and_switch(self):
        temp=self.enterContext(TemporaryDirectory())
        base=Path(temp)/'config'
        cardpointe_settings.save(base,'uat',{'site':'example-uat','merchant_id':'123','username':'user','password':'test'})
        self.enterContext(patch.object(self.main,'CARDPOINTE_CONFIG',base))
        self.enterContext(patch.object(self.main,'CARDPOINTE_SANDBOX_LEDGER_READY',True))
        gateway=Mock(merchant_id='123',base='https://example-uat.cardconnect.com/cardconnect/rest/')
        state={'voided':False,'orderid':None,'amount':None}
        def authorize(**kwargs):
            state.update(orderid=kwargs['order_id'],amount=f"{kwargs['cents']/100:.2f}")
            return {'merchid':'123','retref':'123456789012'}
        def inquire(_):
            return {'merchid':'123','retref':'123456789012','orderid':state['orderid'],
                'amount':state['amount'],'respstat':'A','setlstat':'Voided' if state['voided'] else 'Queued for Capture','voidable':'Y'}
        gateway.authorize.side_effect=authorize
        gateway.inquire.side_effect=inquire
        gateway.void.side_effect=lambda _:state.update(voided=True)
        self.enterContext(patch.object(self.main.cardpointe,'CardPointe',return_value=gateway))
        self.setup_register()
        headers={'origin':'https://pos.example.test'}
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'uat'},headers=headers).status_code,200)
        raw=self.payload(method='credit_card')
        manual=self.owner.post('/api/register/checkout',json=raw)
        self.assertEqual(manual.status_code,409,manual.text)
        result=self.owner.post('/api/register/cardpointe/uat-submit',json={'order':raw,'token':'9000000000000000','expiry':'1230'},headers=headers)
        self.assertEqual(result.status_code,200,result.text)
        order=result.json()['order']
        eid=order['entity_id']
        with self.main.get_db() as db:
            payment=db.execute('SELECT id,round(amount*100) FROM payments WHERE entity_id=?',(eid,)).fetchone()
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'production'},headers=headers).status_code,409)
        refund=self.owner.post(f'/api/order/{eid}/refund',json={'gateway_refund':True,'request_key':uuid4().hex,
            'payment_id':payment[0],'cents':int(payment[1]),'reason':'Sandbox cleanup'},headers=headers)
        self.assertEqual(refund.status_code,200,refund.text)
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'production'},headers=headers).status_code,409)
        preview=self.owner.post(f'/api/order/{eid}/removal/preview',json={})
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()['blockers'],[])
        key=uuid4().hex
        start=self.owner.post(f'/api/order/{eid}/removal',json={'action':'start','request_key':key,
            'digest':preview.json()['digest'],'reason':'Sandbox cleanup'})
        self.assertEqual(start.status_code,200,start.text)
        finish=self.owner.post(f'/api/order/{eid}/removal',json={'action':'complete','request_key':key,'digest':start.json()['digest']})
        self.assertEqual(finish.status_code,200,finish.text)
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'production'},headers=headers).status_code,200)
        gateway.authorize.assert_called_once()
        gateway.void.assert_called_once()
