"""Exercise sandbox checkout, refund, removal and environment transition together."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from uuid import uuid4
from test_retail_register import RetailRegisterTest
from app import cardpointe_settings


class SandboxPosFlow(RetailRegisterTest):
    def test_sales_staff_can_process_sandbox_checkout_without_admin_settings_access(self):
        temp=self.enterContext(TemporaryDirectory())
        base=Path(temp)/'config'
        cardpointe_settings.save(base,'uat',{'site':'example-uat','merchant_id':'123','username':'user','password':'test'})
        self.enterContext(patch.object(self.main,'CARDPOINTE_CONFIG',base))
        self.enterContext(patch.object(self.main,'CARDPOINTE_SANDBOX_LEDGER_READY',True))
        gateway=Mock(merchant_id='123',base='https://example-uat.cardconnect.com/cardconnect/rest/')
        gateway.authorize.side_effect=lambda **kwargs:{'merchid':'123','retref':'123456789012'}
        gateway.inquire.side_effect=lambda ref:{'merchid':'123','retref':ref,'respstat':'A',
            'orderid':gateway.authorize.call_args.kwargs['order_id'],
            'amount':f"{gateway.authorize.call_args.kwargs['cents']/100:.2f}",'setlstat':'Queued for Capture'}
        self.enterContext(patch.object(self.main.cardpointe,'CardPointe',return_value=gateway))
        worker,_,_=self.add_staff('sandbox-sales',[(1,'sales')])
        self.setup_register(worker)
        headers={'origin':'https://pos.example.test'}
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'uat'},headers=headers).status_code,200)
        self.assertEqual(self.owner.put('/api/settings/cardpointe-pos-checkout',json={
            'environment':'uat','enabled':True,'merchant_approved':False,
            'merchant_id':'123','site':'example-uat','confirmation':''},headers=headers).status_code,200)
        self.assertEqual(worker.get('/api/settings/cardpointe').status_code,403)
        context=worker.get('/api/settings/cardpointe/sandbox?scope=register')
        self.assertEqual(context.status_code,200,context.text)
        self.assertTrue(context.json()['ledger_enabled'])
        with self.main.get_rw() as db, db:
            db.execute("INSERT INTO catalog(sku,name,price,stock_status,stock_quantity) VALUES('TEST-ROSE','Roses',10,'in-stock',3)")
        cart=self.cart(items=[{'sku':'TEST-ROSE','name':'Roses','qty':'2','price':'10','discount':'0'}])
        raw=self.payload(cart,method='credit_card',client=worker)
        result=worker.post('/api/register/cardpointe/uat-submit',json={'order':raw,'token':'9000000000000000','expiry':'1230'},headers=headers)
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()['order_saved'])
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='TEST-ROSE'").fetchone()[0],3)
        admin_attempts=self.owner.get('/api/settings/cardpointe/sandbox').json()['attempts']
        self.assertTrue(any(row.get('order_number')==result.json()['order']['increment_id'] for row in admin_attempts))
        gateway.authorize.assert_called_once()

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
        self.assertEqual(self.owner.put('/api/settings/cardpointe-pos-checkout',json={
            'environment':'uat','enabled':True,'merchant_approved':False,
            'merchant_id':'123','site':'example-uat','confirmation':''},headers=headers).status_code,200)
        raw=self.payload(method='credit_card')
        manual=self.owner.post('/api/register/checkout',json=raw)
        self.assertEqual(manual.status_code,409,manual.text)
        result=self.owner.post('/api/register/cardpointe/uat-submit',json={'order':raw,'token':'9000000000000000','expiry':'1230'},headers=headers)
        self.assertEqual(result.status_code,200,result.text)
        order=result.json()['order']
        eid=order['entity_id']
        saved_attempts=self.owner.get('/api/settings/cardpointe/sandbox').json()['attempts']
        self.assertTrue(any(row.get('order_number')==order['increment_id'] for row in saved_attempts))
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
