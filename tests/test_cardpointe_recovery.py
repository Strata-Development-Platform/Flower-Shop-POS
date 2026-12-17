import sqlite3
import unittest
from unittest.mock import Mock
from app import gateway_attempts as attempts, cardpointe_execution as execution
from app.cardpointe import GatewayUncertain

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.key=attempts.prepare(self.db,checkout_key="recovery",provider="cardpointe",merchant="123",
            environment="uat",amount_cents=1000,actor="1",context_hash="a"*64)["id"]
        attempts.claim(self.db,self.key)
        self.gateway=Mock(merchant_id="123")
        self.evidence={"merchid":"123","orderid":self.key,"retref":"123456789012",
            "respstat":"A","respcode":"000","setlstat":"Queued for Capture","amount":"10.00"}

    def test_verified_approval(self):
        attempts.record(self.db,self.key,status="uncertain")
        self.gateway.inquire_order.return_value=[self.evidence]
        row=execution.reconcile(self.db,self.gateway,self.key,environment="uat")
        self.assertEqual(row["status"],"approved")
        self.assertEqual(row["retrieval_ref"],"123456789012")
        self.gateway.authorize.assert_not_called()
        self.assertFalse(attempts.claim(self.db,self.key))

    def test_mismatched_evidence_remains_uncertain(self):
        attempts.record(self.db,self.key,status="uncertain")
        self.gateway.inquire_order.return_value=[{**self.evidence,"amount":"9.00"}]
        self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"uncertain")

    def test_decline_requires_matching_amount_before_releasing_attempt(self):
        attempts.record(self.db,self.key,status="uncertain")
        decline={**self.evidence,"respstat":"C","setlstat":"Declined"}
        for value in ("9.00", None, 10):
            with self.subTest(amount=value):
                self.gateway.inquire_order.return_value=[{**decline,"amount":value}]
                self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"uncertain")
                self.assertFalse(attempts.claim(self.db,self.key))
        self.gateway.inquire_order.return_value=[decline]
        self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"declined")
        self.gateway.authorize.assert_not_called()

    def test_ambiguous_and_missing_evidence(self):
        attempts.record(self.db,self.key,status="review")
        for value in ([],[self.evidence,self.evidence]):
            self.gateway.inquire_order.return_value=value
            self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"review")
        self.gateway.inquire_order.side_effect=GatewayUncertain("network")
        self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"review")

    def test_active_sender_cannot_be_reconciled(self):
        with self.assertRaises(ValueError):
            execution.reconcile(self.db,self.gateway,self.key,environment="uat")
        self.gateway.inquire_order.assert_not_called()

    def test_accepted_for_funding_recovery(self):
        attempts.record(self.db,self.key,status="uncertain")
        self.gateway.inquire_order.return_value=[{**self.evidence,"setlstat":"Accepted"}]
        self.assertEqual(execution.reconcile(self.db,self.gateway,self.key,environment="uat")["status"],"approved")

    def test_sandbox_receipt_preview_is_read_only_and_rejects_sensitive_fields(self):
        import json
        attempts.record(self.db,self.key,status="approved",retrieval_ref="123456789012")
        row=attempts.get(self.db,self.key)
        self.gateway.base="https://example-uat.cardconnect.com/cardconnect/rest/"
        self.gateway.inquire.return_value={**self.evidence,"authcode":"A12345","avsresp":"Y","cvvresp":"M",
            "receiptData":{"nameOnCard":"Synthetic Customer","card":"4111111111111111"},
            "account":"4111111111111111","token":"9000000000000000","emvTagData":"sensitive"}
        result=execution.inspect_test_receipt(self.gateway,row,environment="uat")
        self.assertEqual(result["authorization_code"],"A12345")
        self.assertEqual(result["avs_code"],"Y");self.assertEqual(result["cvv_code"],"M")
        self.assertTrue(result["receipt_data_present"]);self.assertTrue(result["emv_data_present"])
        encoded=json.dumps(result)
        for value in ("Synthetic Customer","4111111111111111","9000000000000000","sensitive"):
            self.assertNotIn(value,encoded)
        self.assertEqual(attempts.get(self.db,self.key),row)
        self.gateway.authorize.assert_not_called()
        self.gateway.inquire.return_value.update(authcode="4111111111111111",avsresp="<script>",cvvresp="123")
        result=execution.inspect_test_receipt(self.gateway,row,environment="uat")
        self.assertIsNone(result["authorization_code"]);self.assertIsNone(result["avs_code"]);self.assertIsNone(result["cvv_code"])
        self.gateway.inquire.return_value.update(receiptData="unexpected",emvTagData={"unexpected":True})
        result=execution.inspect_test_receipt(self.gateway,row,environment="uat")
        self.assertFalse(result["receipt_data_present"]);self.assertFalse(result["emv_data_present"])

    def test_receipt_preview_rejects_production_and_unmatched_evidence(self):
        attempts.record(self.db,self.key,status="approved",retrieval_ref="123456789012")
        row=attempts.get(self.db,self.key)
        self.gateway.base="https://example-uat.cardconnect.com/cardconnect/rest/"
        self.gateway.inquire.return_value={**self.evidence,"amount":"9.00"}
        with self.assertRaises(ValueError):execution.inspect_test_receipt(self.gateway,row,environment="uat")
        self.gateway.inquire.reset_mock()
        self.gateway.base="https://example.cardconnect.com/cardconnect/rest/"
        with self.assertRaises(ValueError):execution.inspect_test_receipt(self.gateway,row,environment="uat")
        self.gateway.inquire.assert_not_called()

    def test_receipt_request_is_opt_in_and_restricted_to_sandbox(self):
        row=attempts.prepare(self.db,checkout_key="another-checkout",provider="cardpointe",merchant="123",
            environment="uat",amount_cents=1000,actor="1",context_hash="b"*64)
        self.gateway.base="https://example.cardconnect.com/cardconnect/rest/"
        with self.assertRaises(ValueError):
            execution.execute(self.db,self.gateway,row["id"],token="9000000000000000",
                              expiry="0129",environment="uat",receipt_preview=True)
        self.assertEqual(attempts.get(self.db,row["id"])["status"],"pending")
        self.gateway.base="https://example-uat.cardconnect.com/cardconnect/rest/"
        self.gateway.authorize.return_value={"merchid":"123","retref":"123456789012"}
        self.gateway.inquire.return_value={**self.evidence,"orderid":row["id"]}
        result=execution.execute(self.db,self.gateway,row["id"],token="9000000000000000",
                                 expiry="0129",environment="uat",receipt_preview=True)
        self.assertEqual(result["status"],"approved")
        self.assertIs(self.gateway.authorize.call_args.kwargs["receipt"],True)

class StaffRecoveryContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_sandbox_receipt_preview_requires_admin_and_same_origin(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from fastapi.responses import JSONResponse
        from app import main
        request=SimpleNamespace(headers={},base_url='https://pos.test/')
        with patch.object(main,'guard',new=AsyncMock(return_value=None)), \
             patch.object(main,'sandbox_admin',return_value=JSONResponse({'error':'admin'},403)):
            self.assertEqual((await main.cardpointe_sandbox_receipt_preview(request,'id')).status_code,403)
        with patch.object(main,'guard',new=AsyncMock(return_value=None)), \
             patch.object(main,'sandbox_admin',return_value=None):
            self.assertEqual((await main.cardpointe_sandbox_receipt_preview(request,'id')).status_code,403)

    async def test_sandbox_receipt_preview_is_limited_to_original_operator(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from app import main
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'pos.db'
            with sqlite3.connect(path) as db:
                attempts.initialize(db);db.commit()
                row=attempts.prepare(db,checkout_key='sandbox-checkout',provider='cardpointe',
                    merchant='123',environment='uat',amount_cents=1000,actor='1',context_hash='a'*64)
                attempts.claim(db,row['id']);attempts.record(db,row['id'],status='approved',retrieval_ref='123456789012')
            gateway=Mock(merchant_id='123',base='https://example-uat.cardconnect.com/cardconnect/rest/')
            gateway.inquire.return_value={'merchid':'123','orderid':row['id'],'retref':'123456789012',
                'respstat':'A','respcode':'000','setlstat':'Queued for Capture','amount':'10.00'}
            with patch.object(main,'get_db',side_effect=lambda:sqlite3.connect(path)), \
                 patch.object(main.cardpointe_settings,'read',return_value={'site':'example-uat'}), \
                 patch.object(main.cardpointe,'CardPointe',return_value=gateway):
                self.assertEqual(main.sandbox_receipt_preview(row['id'],'2').status_code,404)
                gateway.inquire.assert_not_called()
                response=main.sandbox_receipt_preview(row['id'],'1')
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.headers['cache-control'],'no-store')
    async def test_order_and_retail_pass_scoped_draft_hooks(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from app import main, staff, gateway_recovery_drafts as drafts
        user=SimpleNamespace(id=1,location=2,register=3)
        context=staff.CURRENT.set(user);self.addCleanup(staff.CURRENT.reset,context)
        request=SimpleNamespace(query_params={})
        body={'request_key':'staff-checkout-001','sender_name':'Synthetic','designer':None}
        complete=AsyncMock(return_value={'ok':True})
        with patch.object(main.cardpointe_settings,'lock',return_value=nullcontext()), \
             patch.object(main,'get_db',side_effect=lambda:sqlite3.connect(':memory:')), \
             patch.object(main,'production_payment_guard',return_value=None),patch.object(main,'production_gateway'), \
             patch.object(main.gateway_production,'complete_order',new=complete):
            self.assertEqual(await main.production_order_submit(request,body,None,None),{'ok':True})
            hook=complete.await_args.kwargs['on_reserve']
            self.assertTrue(callable(hook))
            db=sqlite3.connect(':memory:');self.addCleanup(db.close)
            db.execute(drafts.SCHEMA);db.execute(main.order_drafts.SCHEMA);db.execute('BEGIN IMMEDIATE');hook(db,'2026-12-03')
            self.assertEqual(drafts.get(db,main.SECRET,key=body['request_key'],actor='1',location=2,register=3)['body'],body)
            raw={'request_key':'staff-register-001','sender':{'name':'Synthetic register'},
                 'designer':None,'delivery_date':'2026-12-03','pickup_time':'12:00'}
            normalized={field:raw[field] for field in ('request_key','designer','delivery_date','pickup_time')}
            self.assertEqual(await main.production_order_submit(
                request,normalized,None,None,retail_checkout=True,recovery_body=raw),{'ok':True})
            hook=complete.await_args.kwargs['on_reserve'];hook(db,'2026-12-03')
            saved=drafts.get(db,main.SECRET,key=raw['request_key'],actor='1',location=2,register=3)
            self.assertEqual(saved['kind'],'register');self.assertEqual(saved['body'],raw)

    async def test_collection_saves_original_checkout_and_customer_binding(self):
        from contextlib import nullcontext
        from types import SimpleNamespace
        from unittest.mock import patch
        from app import main, gateway_recovery_drafts as drafts
        user=SimpleNamespace(id=1,location=2,register=3)
        body={'request_key':'staff-collection-001','method':'credit_card','amount':'10'}
        db=sqlite3.connect(':memory:');self.addCleanup(db.close)
        db.execute(drafts.SCHEMA);db.execute('BEGIN IMMEDIATE')
        with patch.object(main.cardpointe_settings,'lock',return_value=nullcontext()), \
             patch.object(main,'production_gateway'),patch.object(main,'gateway_account_preflight',create=True), \
             patch.object(main,'gateway_account_post',create=True), \
             patch.object(main.gateway_production,'complete_collection') as complete:
            main.production_collection_submit('42',body,user,None,None)
            complete.call_args.kwargs['on_reserve'](db,'2026-12-03')
        saved=drafts.get(db,main.SECRET,key=body['request_key'],actor='1',location=2,register=3)
        self.assertEqual(saved['kind'],'collection')
        self.assertEqual(saved['body']['customer_id'],'42');self.assertEqual(saved['body']['checkout'],body)

    async def test_saved_order_draft_requires_original_staff_register_and_https(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from app import main, staff, gateway_recovery_drafts as drafts
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'pos.db'
            secret=b'synthetic-test-secret-1234567890'
            key='staff-checkout-001'
            with sqlite3.connect(path) as db:
                attempts.initialize(db);db.execute(drafts.SCHEMA);db.commit()
                def save(db,stamp):
                    drafts.put(db,secret,key=key,actor='1',location=2,register=3,kind='order',
                               body={'request_key':key,'sender_name':'Synthetic'},created_at=stamp)
                attempts.reserve_production(db,checkout_key=key,merchant='123',amount_cents=1000,
                    actor='1',context_hash='a'*64,on_reserve=save)
            user=SimpleNamespace(id=1,location=2,register=3,allows=lambda permission:permission=='sell')
            context=staff.CURRENT.set(user);self.addCleanup(staff.CURRENT.reset,context)
            request=SimpleNamespace(url=SimpleNamespace(scheme='https'))
            with patch.object(main,'guard',new=AsyncMock(return_value=None)),patch.object(main,'DEMO_MODE',False), \
                 patch.object(main,'SECRET',secret),patch.object(main,'get_db',side_effect=lambda:sqlite3.connect(path)):
                result=await main.production_payment_recovery_draft(request,key)
                self.assertEqual(json.loads(result.body)['body']['sender_name'],'Synthetic')
                self.assertEqual(result.headers['cache-control'],'no-store')
                user.register=4
                self.assertEqual((await main.production_payment_recovery_draft(request,key)).status_code,404)
                user.register=3;request.url.scheme='http'
                self.assertEqual((await main.production_payment_recovery_draft(request,key)).status_code,403)

    async def test_draft_kind_requires_its_specific_permission(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from app import main, staff, gateway_recovery_drafts as drafts
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'pos.db';secret=b'synthetic-test-secret-1234567890'
            with sqlite3.connect(path) as db:
                attempts.initialize(db);db.execute(drafts.SCHEMA);db.commit()
                for kind in ('order','register','collection'):
                    key='staff-'+kind+'-reference'
                    def save(db,stamp):
                        drafts.put(db,secret,key=key,actor='1',location=2,register=3,kind=kind,
                                   body={'request_key':key},created_at=stamp)
                    attempts.reserve_production(db,checkout_key=key,merchant='123',amount_cents=1000,
                        actor='1',context_hash='a'*64,on_reserve=save)
            user=SimpleNamespace(id=1,location=2,register=3,allows=lambda permission:permission=='collect')
            context=staff.CURRENT.set(user);self.addCleanup(staff.CURRENT.reset,context)
            request=SimpleNamespace(url=SimpleNamespace(scheme='https'))
            with patch.object(main,'guard',new=AsyncMock(return_value=None)),patch.object(main,'DEMO_MODE',False), \
                 patch.object(main,'SECRET',secret),patch.object(main,'get_db',side_effect=lambda:sqlite3.connect(path)):
                self.assertEqual(json.loads((await main.production_payment_recovery_draft(request,'staff-collection-reference')).body)['kind'],'collection')
                self.assertEqual((await main.production_payment_recovery_draft(request,'staff-order-reference')).status_code,404)
                self.assertEqual((await main.production_payment_recovery_draft(request,'staff-register-reference')).status_code,404)
                user.allows=lambda permission:permission=='sell'
                self.assertEqual((await main.production_payment_recovery_draft(request,'staff-collection-reference')).status_code,404)
                self.assertEqual(json.loads((await main.production_payment_recovery_draft(request,'staff-register-reference')).body)['kind'],'register')

    async def test_context_only_exposes_the_authenticated_staff_references(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from app import main, staff
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'pos.db'
            with sqlite3.connect(path) as db:
                attempts.initialize(db)
                db.commit()
                for actor,key in [('1','staff-checkout-001'),('2','staff-checkout-002')]:
                    attempts.reserve_production(db,checkout_key=key,merchant='123',amount_cents=1000,
                        actor=actor,context_hash='a'*64)
            user=SimpleNamespace(id=1,location=1,register=1,allows=lambda permission:permission=='sell')
            token=staff.CURRENT.set(user)
            self.addCleanup(staff.CURRENT.reset,token)
            request=SimpleNamespace(url=SimpleNamespace(scheme='https'))
            with patch.object(main,'guard',new=AsyncMock(return_value=None)), \
                 patch.object(main,'DEMO_MODE',False), patch.object(main,'get_db',side_effect=lambda:sqlite3.connect(path)), \
                 patch.object(main,'cardpointe_production_enabled',return_value=False):
                result=await main.production_payment_context(request)
            data=json.loads(result.body)
            self.assertFalse(data['enabled'])
            self.assertEqual(data['unresolved'],[{'reference':'staff-checkout-001','status':'pending'}])
            self.assertEqual(result.headers['cache-control'],'no-store')
            request.url.scheme='http'
            with patch.object(main,'guard',new=AsyncMock(return_value=None)), \
                 patch.object(main,'DEMO_MODE',False), patch.object(main,'get_db',side_effect=lambda:sqlite3.connect(path)):
                insecure=await main.production_payment_context(request)
            self.assertEqual(insecure.status_code,403)
            self.assertNotIn('staff-checkout-001',insecure.body.decode())

class ProductionReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_account_void_cannot_execute_with_production_gate_closed(self):
        from unittest.mock import patch
        from app import main
        with patch.object(main,'DEMO_MODE',False),patch.object(main,'cardpointe_production_enabled',return_value=False), \
             patch.object(main,'production_gateway') as gateway:
            result=main.admin_collection_void_action('session',None,{},'submit')
        self.assertEqual(result.status_code,403)
        gateway.assert_not_called()

    async def test_account_void_route_requires_admin_and_same_origin_https(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from fastapi.responses import JSONResponse
        from app import main
        request=SimpleNamespace(url=SimpleNamespace(scheme='http'),headers={},base_url='http://pos.test/')
        with patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=JSONResponse({'error':'admin'},403))):
            self.assertEqual((await main.admin_collection_void(request,'submit')).status_code,403)
        with patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)):
            self.assertEqual((await main.admin_collection_void(request,'submit')).status_code,403)

    async def test_retention_route_requires_admin_and_same_origin_https(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from fastapi.responses import JSONResponse
        from app import main
        request=SimpleNamespace(url=SimpleNamespace(scheme='http'),headers={},base_url='http://pos.test/')
        with patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=JSONResponse({'error':'admin'},403))):
            self.assertEqual((await main.admin_recovery_retention(request,'apply')).status_code,403)
        with patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)):
            self.assertEqual((await main.admin_recovery_retention(request,'apply')).status_code,403)

    async def test_retention_cleanup_requires_review_and_audits_atomically(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from app import main, gateway_recovery_drafts as drafts
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'pos.db'
            with sqlite3.connect(path) as db:
                attempts.initialize(db);db.execute(drafts.SCHEMA)
                db.execute('CREATE TABLE audit_log(at TEXT,actor TEXT,tbl TEXT,row_id TEXT,field TEXT,old TEXT,new TEXT)')
                db.execute("INSERT INTO gateway_recovery_drafts VALUES('production-test-001','1',2,3,'order','digest',x'00','2020-01-01')")
                db.execute("""INSERT INTO gateway_payment_attempts
                    (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
                    VALUES('attempt','production-test-001','cardpointe','123','production',100,'1','hash','declined','2020-01-01','2020-01-01')""")
            user=SimpleNamespace(id=1,location=2,register=3,admin=True,must_change_password=False,username='admin')
            connect=lambda:sqlite3.connect(path)
            with patch.object(main,'get_rw',side_effect=connect),patch.object(main.staff,'session',return_value=user):
                preview=main.admin_recovery_retention_action('session',user,{'days':90},'preview')
                plan=json.loads(preview.body);self.assertEqual(plan['count'],1)
                self.assertNotIn('keys',plan)
                result=main.admin_recovery_retention_action('session',user,{'days':90,'review_hash':'0'*64},'apply')
                self.assertEqual(result.status_code,409)
                with patch.object(main,'audit',side_effect=sqlite3.OperationalError('simulated')):
                    result=main.admin_recovery_retention_action('session',user,{'days':90,'review_hash':plan['review_hash']},'apply')
                    self.assertEqual(result.status_code,409)
                with connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM gateway_recovery_drafts').fetchone()[0],1)
                result=main.admin_recovery_retention_action('session',user,{'days':90,'review_hash':plan['review_hash']},'apply')
                self.assertTrue(json.loads(result.body)['ok'])
            with connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM gateway_recovery_drafts').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM gateway_payment_attempts').fetchone()[0],1)
                self.assertEqual(db.execute('SELECT count(*) FROM audit_log').fetchone()[0],1)

    async def test_review_includes_only_recent_posted_production_evidence(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from app import main
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'pos.db'
            with sqlite3.connect(path) as db:
                attempts.initialize(db)
                db.executescript('''CREATE TABLE storefront_payment_sessions(request_key TEXT);
                    CREATE TABLE payments(id INTEGER PRIMARY KEY,entity_id INTEGER);
                    INSERT INTO payments VALUES(1,42);
                    CREATE TABLE orders(entity_id INTEGER PRIMARY KEY,increment_id TEXT);
                    INSERT INTO orders VALUES(42,'INV-42'),(43,'INV-43');
                    CREATE TABLE invoice_collections(account_request_key TEXT,entity_id INTEGER);
                    INSERT INTO invoice_collections VALUES('account-payment-01',42),('account-payment-01',43);
                    CREATE TABLE gateway_refund_intents(request_key TEXT,attempt_id TEXT,status TEXT,amount_cents INTEGER,actor TEXT,updated_at TEXT,created_at TEXT);
                    CREATE TABLE gateway_collection_refund_intents(request_key TEXT,attempt_id TEXT,status TEXT,amount_cents INTEGER,actor TEXT,updated_at TEXT,created_at TEXT);''')
                db.execute("CREATE TABLE gateway_collection_void_batches(request_key TEXT,attempt_id TEXT,status TEXT,amount_cents INTEGER,actor TEXT,updated_at TEXT,created_at TEXT)")
                db.commit()
                row=attempts.reserve_production(db,checkout_key='production-test-001',merchant='123',amount_cents=1000,actor='1',context_hash='a'*64)
                attempts.claim(db,row['id']);attempts.record(db,row['id'],status='approved',retrieval_ref='12345')
                attempts.post(db,row['id'],ledger_writer=lambda *_:'payments:1')
                account=attempts.reserve_production(db,checkout_key='account-payment-01',merchant='123',amount_cents=2000,actor='1',context_hash='c'*64)
                attempts.claim(db,account['id']);attempts.record(db,account['id'],status='approved',retrieval_ref='12346')
                attempts.post(db,account['id'],ledger_writer=lambda *_:'account:account-payment-01')
                attempts.reserve_production(db,checkout_key='production-test-002',merchant='123',amount_cents=2000,actor='1',context_hash='b'*64)
            def connect():
                db=sqlite3.connect(path);db.row_factory=sqlite3.Row;return db
            with patch.object(main,'cardpointe_admin_guard',new=AsyncMock(return_value=None)),patch.object(main,'get_db',side_effect=connect):
                result=await main.production_review_queue(SimpleNamespace(url=SimpleNamespace(scheme='https')))
            data=json.loads(result.body)
            posted={r['checkout_key']:r for r in data['recent_posted']}
            self.assertEqual(set(posted),{'production-test-001','account-payment-01'})
            self.assertEqual(posted['production-test-001']['entity_id'],42)
            self.assertEqual([r['increment_id'] for r in posted['account-payment-01']['invoices']],['INV-42','INV-43'])
            self.assertEqual([r['checkout_key'] for r in data['attempts']],['production-test-002'])
            self.assertEqual(result.headers['cache-control'],'no-store')
