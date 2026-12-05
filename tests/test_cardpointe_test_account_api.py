import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch, Mock
from uuid import uuid4
import test_locations as fixtures
from app import cardpointe_settings


class SandboxTestAccountApiTests(unittest.TestCase):
    setUp=fixtures.LocationTest.setUp
    client=fixtures.LocationTest.client
    sign_in_temporary=fixtures.LocationTest.sign_in_temporary
    change_temporary_password=fixtures.LocationTest.change_temporary_password
    post=fixtures.LocationTest.post
    get=fixtures.LocationTest.get
    add_staff=fixtures.LocationTest.add_staff

    def test_collector_can_process_only_designated_test_account(self):
        temp=self.enterContext(TemporaryDirectory())
        base=Path(temp)/'config'
        cardpointe_settings.save(base,'uat',{'site':'example-uat','merchant_id':'123','username':'user','password':'test'})
        self.enterContext(patch.object(self.main,'CARDPOINTE_CONFIG',base))
        gateway=Mock(merchant_id='123',base='https://example-uat.cardconnect.com/cardconnect/rest/')
        gateway.authorize.side_effect=lambda **kw:{'merchid':'123','retref':'123456789012'}
        gateway.inquire.side_effect=lambda ref:{'merchid':'123','retref':ref,'respstat':'A','setlstat':'Queued for Capture',
            'orderid':gateway.authorize.call_args.kwargs['order_id'],'amount':f"{gateway.authorize.call_args.kwargs['cents']/100:.2f}"}
        self.enterContext(patch.object(self.main.cardpointe,'CardPointe',return_value=gateway))
        collector,_,_=self.add_staff('sandbox-collector',[(1,'collect')])
        self.post(collector,'/api/staff/register',{'register_id':1})
        headers={'origin':'https://pos.example.test'}
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'uat'},headers=headers).status_code,200)
        cid=self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'Collector'},headers=headers).json()['customer_id']
        self.post(self.owner,'/api/orders',{'items':[{'name':'Test','price':'20'}],'delivery_charge':'0',
            'order_type':'Walk-In / Taken','charge_to_house_account':True,'customer_id':cid})
        context=collector.get('/api/settings/cardpointe/sandbox')
        self.assertEqual(context.status_code,200,context.text)
        self.assertTrue(context.json()['account_enabled'])
        self.assertEqual(collector.get('/api/settings/cardpointe/test-accounts').status_code,403)
        quote=self.post(collector,f'/api/collections/accounts/{cid}/quote',{'method':'credit_card','amount':'5'})
        body={'method':'credit_card','amount':'5','request_key':uuid4().hex,'quote_hash':quote['quote_hash']}
        result=collector.post(f'/api/collections/accounts/{cid}/cardpointe/uat-submit',
            json={'order':body,'token':'9000000000000000','expiry':'1230'},headers=headers)
        self.assertEqual(result.status_code,200,result.text)
        self.assertTrue(result.json()['collection_saved'])
        self.post(self.owner,'/api/orders',{'items':[{'name':'Second test','price':'20'}],'delivery_charge':'0',
            'order_type':'Walk-In / Taken','charge_to_house_account':True,'customer_id':cid})
        quote=self.post(collector,f'/api/collections/accounts/{cid}/quote',{'method':'credit_card','amount':'30'})
        multiple={'method':'credit_card','amount':'30','request_key':uuid4().hex,'quote_hash':quote['quote_hash']}
        denied=collector.post(f'/api/collections/accounts/{cid}/cardpointe/uat-submit',
            json={'order':multiple,'token':'9000000000000000','expiry':'1230'},headers=headers)
        self.assertNotEqual(denied.status_code,200,denied.text)
        gateway.authorize.assert_called_once()

    def test_new_test_account_order_blocks_production_until_removed(self):
        temp=self.enterContext(TemporaryDirectory())
        base=Path(temp)/'config'
        cardpointe_settings.save(base,'uat',{'site':'example-uat','merchant_id':'123','username':'user','password':'test'})
        self.enterContext(patch.object(self.main,'CARDPOINTE_CONFIG',base))
        headers={'origin':'https://pos.example.test'}
        created=self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'Checkout'},headers=headers)
        self.assertEqual(created.status_code,409,created.text)
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'uat'},headers=headers).status_code,200)
        created=self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'Checkout'},headers=headers)
        self.assertEqual(created.status_code,200,created.text)
        cid=created.json()['customer_id']
        order=self.post(self.owner,'/api/orders',{'items':[{'name':'Test flowers','price':'20'}],
            'delivery_charge':'0','order_type':'Walk-In / Taken','charge_to_house_account':True,'customer_id':cid})
        with self.main.get_db() as db:
            self.assertTrue(db.execute('SELECT 1 FROM cardpointe_test_account_orders WHERE entity_id=? AND customer_id=?',
                (order['entity_id'],cid)).fetchone())
        self.post(self.owner,f'/api/collections/accounts/{cid}/quote',{'method':'cash','amount':'100'},409)
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'production'},headers=headers).status_code,409)
        self.assertEqual(self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'Oops','customer_id':1},headers=headers).status_code,400)

    def test_test_account_payment_refund_and_removal(self):
        temp=self.enterContext(TemporaryDirectory())
        base=Path(temp)/'config'
        cardpointe_settings.save(base,'uat',{'site':'example-uat','merchant_id':'123','username':'user','password':'test'})
        self.enterContext(patch.object(self.main,'CARDPOINTE_CONFIG',base))
        gateway=Mock(merchant_id='123',base='https://example-uat.cardconnect.com/cardconnect/rest/')
        state={'voided':False,'orderid':None,'amount':None}
        def authorize(**kwargs):
            state.update(orderid=kwargs['order_id'],amount=f"{kwargs['cents']/100:.2f}")
            return {'merchid':'123','retref':'123456789012'}
        gateway.authorize.side_effect=authorize
        gateway.inquire.side_effect=lambda ref:{'merchid':'123','retref':ref,'orderid':state['orderid'],
            'amount':state['amount'],'respstat':'A','setlstat':'Voided' if state['voided'] else 'Queued for Capture','voidable':'Y'}
        gateway.void.side_effect=lambda _:state.update(voided=True)
        self.enterContext(patch.object(self.main.cardpointe,'CardPointe',return_value=gateway))
        self.post(self.owner,'/api/staff/register',{'register_id':1})
        real=self.post(self.owner,'/api/orders',{'items':[{'name':'Real flowers','price':'20'}],
            'delivery_charge':'0','order_type':'Walk-In / Taken','charge_to_house_account':True,
            'new_customer':{'name':'Real customer'}})
        real_cid=self.get(self.owner,f"/api/order/{real['entity_id']}")['customer_id']
        headers={'origin':'https://pos.example.test'}
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'uat'},headers=headers).status_code,200)
        cid=self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'House account'},headers=headers).json()['customer_id']
        order=self.post(self.owner,'/api/orders',{'items':[{'name':'Test flowers','price':'20'}],
            'delivery_charge':'0','order_type':'Walk-In / Taken','charge_to_house_account':True,'customer_id':cid})
        eid=order['entity_id']
        def collection_body(customer):
            quote=self.post(self.owner,f'/api/collections/accounts/{customer}/quote',{'method':'credit_card','amount':'5'})
            return {'method':'credit_card','amount':'5','request_key':uuid4().hex,'quote_hash':quote['quote_hash']},quote
        real_body,_=collection_body(real_cid)
        rejected=self.owner.post(f'/api/collections/accounts/{real_cid}/cardpointe/preflight',json=real_body,headers=headers)
        self.assertNotEqual(rejected.status_code,200,rejected.text)
        rejected=self.owner.post(f'/api/collections/accounts/{real_cid}/cardpointe/uat-submit',
            json={'order':real_body,'token':'9000000000000000','expiry':'1230'},headers=headers)
        self.assertNotEqual(rejected.status_code,200,rejected.text)
        gateway.authorize.assert_not_called()
        body,quote=collection_body(cid)
        response=self.owner.post(f'/api/collections/accounts/{cid}/cardpointe/uat-submit',
            json={'order':body,'token':'9000000000000000','expiry':'1230'},headers=headers)
        self.assertEqual(response.status_code,200,response.text)
        collection=response.json()['collection']['collection_id']
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'production'},headers=headers).status_code,409)
        refund_body={'gateway_refund':True,'kind':'collection','request_key':uuid4().hex,
            'payment_id':collection,'cents':500,'expected_refund_cents':quote['total_cents'],'reason':'Sandbox cleanup'}
        gateway.base='https://example.cardconnect.com/cardconnect/rest/'
        wrong_gateway=self.owner.post(f'/api/order/{eid}/refund',json=refund_body,headers=headers)
        self.assertEqual(wrong_gateway.status_code,409,wrong_gateway.text)
        gateway.void.assert_not_called()
        gateway.base='https://example-uat.cardconnect.com/cardconnect/rest/'
        refund=self.owner.post(f'/api/order/{eid}/refund',json=refund_body,headers=headers)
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
        switched=self.owner.put('/api/settings/cardpointe-mode',json={'environment':'production'},headers=headers)
        self.assertEqual(switched.status_code,200,switched.text)
        self.post(self.owner,'/api/orders',{'items':[{'name':'Test flowers','price':'20'}],
            'delivery_charge':'0','order_type':'Walk-In / Taken','charge_to_house_account':True,'customer_id':cid},409)
        gateway.authorize.assert_called_once()
        gateway.void.assert_called_once()

    def test_backup_preserves_test_markers_and_refuses_unsafe_production_restore(self):
        import io
        import zipfile
        temp=self.enterContext(TemporaryDirectory())
        base=Path(temp)/'config'
        cardpointe_settings.save(base,'uat',{'site':'example-uat','merchant_id':'123','username':'user','password':'test'})
        self.enterContext(patch.object(self.main,'CARDPOINTE_CONFIG',base))
        headers={'origin':'https://pos.example.test'}
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'uat'},headers=headers).status_code,200)
        cid=self.owner.post('/api/settings/cardpointe/test-accounts',json={'label':'Backup'},headers=headers).json()['customer_id']
        order=self.post(self.owner,'/api/orders',{'items':[{'name':'Test','price':'20'}],'delivery_charge':'0',
            'order_type':'Walk-In / Taken','charge_to_house_account':True,'customer_id':cid})
        with self.main.get_rw() as db:
            db.executescript(Path('src/schema_reference.sql').read_text())
        backup=self.owner.get('/api/admin/backup/download?category=records')
        self.assertEqual(backup.status_code,200,backup.text if backup.status_code!=200 else '')
        with zipfile.ZipFile(io.BytesIO(backup.content)) as archive:
            self.assertIn('data/cardpointe_test_accounts.jsonl',archive.namelist())
            self.assertIn('data/cardpointe_test_account_orders.jsonl',archive.namelist())
        file_headers={'Content-Type':'application/zip'}
        summary=self.owner.post('/api/admin/backup/preview',content=backup.content,headers=file_headers)
        self.assertEqual(summary.status_code,200,summary.text)
        # Model a completed cleanup on the destination; the saved archive still has an open test order.
        with self.main.get_rw() as db:
            db.execute('INSERT INTO refunded_order_removals VALUES(?,?,?)',(order['entity_id'],self.main.now_iso(),1))
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'production'},headers=headers).status_code,200)
        restored=self.owner.post('/api/admin/backup/restore?category=records',content=backup.content,
            headers={**file_headers,'X-POS-Restore':'replace','X-POS-Backup-Digest':summary.json()['digest']})
        self.assertEqual(restored.status_code,409,restored.text)
        self.assertIn('sandbox',restored.text.lower())
        with self.main.get_db() as db:
            self.assertIsNotNone(db.execute('SELECT 1 FROM refunded_order_removals WHERE entity_id=?',(order['entity_id'],)).fetchone())
        self.assertEqual(self.owner.put('/api/settings/cardpointe-mode',json={'environment':'uat'},headers=headers).status_code,200)
        restored=self.owner.post('/api/admin/backup/restore?category=records',content=backup.content,
            headers={**file_headers,'X-POS-Restore':'replace','X-POS-Backup-Digest':summary.json()['digest']})
        self.assertEqual(restored.status_code,200,restored.text)
        with self.main.get_db() as db:
            self.assertIsNotNone(db.execute('SELECT 1 FROM cardpointe_test_accounts WHERE customer_id=?',(cid,)).fetchone())
            self.assertIsNotNone(db.execute('SELECT 1 FROM cardpointe_test_account_orders WHERE entity_id=?',(order['entity_id'],)).fetchone())
            self.assertEqual(db.execute('SELECT mode FROM cardpointe_environment WHERE id=1').fetchone()[0],'uat')
