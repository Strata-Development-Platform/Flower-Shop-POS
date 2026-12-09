import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from app import gateway_attempts as attempts, gateway_collection_refunds as refunds, gateway_refunds
from app.cardpointe import GatewayUncertain

class CollectionRefundTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.db.executescript("""CREATE TABLE registers(id INTEGER,location_id INTEGER,active INTEGER);
            CREATE TABLE invoice_collections(id INTEGER PRIMARY KEY,entity_id INTEGER,location_id INTEGER,
            method TEXT,cents INTEGER,fee_cents INTEGER,fee_tax_cents INTEGER,account_request_key TEXT);
            CREATE TABLE invoice_adjustments(id INTEGER PRIMARY KEY,request_key TEXT UNIQUE,entity_id INTEGER,
            collection_id INTEGER,location_id INTEGER,register_id INTEGER,staff_id INTEGER,kind TEXT,cents INTEGER,
            reason TEXT,posted_at TEXT,fee_cents INTEGER,fee_tax_cents INTEGER);
            INSERT INTO registers VALUES(3,2,1);
            INSERT INTO invoice_collections VALUES(1,7,2,'credit_card',6000,180,12,'collection-test-001');
            INSERT INTO invoice_collections VALUES(2,8,2,'credit_card',4000,120,8,'collection-test-001');""")
        self.db.execute(refunds.SCHEMA)
        self.db.execute(refunds.BATCH_SCHEMA)
        self.db.commit()
        self.key=attempts.prepare(self.db,checkout_key="collection-test-001",provider="cardpointe",
            merchant="123",environment="production",amount_cents=10320,actor="1",context_hash="a"*64)["id"]
        attempts.claim(self.db,self.key)
        attempts.record(self.db,self.key,status="approved",retrieval_ref="123456789012")
        attempts.post(self.db,self.key,ledger_writer=lambda *_:"account:collection-test-001")
        self.user=SimpleNamespace(id=1,location=2,register=3,admin=True,username="admin")
        self.gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
        self.original={"merchid":"123","retref":"123456789012","orderid":self.key,"respstat":"A",
            "amount":"103.20","setlstat":"Accepted","refundable":"Y"}
        self.gateway.inquire.return_value=self.original
        self.pos=Mock()
        self.pos.cardpointe_production_enabled.return_value=True
        self.pos.now_iso.return_value="2026-12-02"
        self.batch_hash=refunds.batch_review_hash({'attempt_id':self.key,'amount_cents':10320,'allocations':[
            {'collection_id':1,'entity_id':7,'principal_cents':6000,'fee_cents':180,'tax_cents':12,'amount_cents':6192},
            {'collection_id':2,'entity_id':8,'principal_cents':4000,'fee_cents':120,'tax_cents':8,'amount_cents':4128}]})
        self.request=dict(key="collection-refund-001",eid=7,collection_id=1,principal=3000,expected=3096,reason="Return")

    def send(self,**changes):
        return refunds.send(self.db,self.gateway,self.user,**{**self.request,**changes})

    def approve(self):
        def refund(ref,amount,order_id):
            self.gateway.inquire.side_effect=lambda ref: self.original if ref=="123456789012" else {
                "merchid":"123","retref":"123456789013","orderid":order_id,"respstat":"A",
                "amount":f"{-amount/100:.2f}","setlstat":"Queued for Capture"}
            return {"merchid":"123","retref":"123456789013"}
        self.gateway.refund.side_effect=refund

    def test_refund_requires_permission_at_the_collecting_location(self):
        from app.staff import Staff
        self.user=Staff(1,"lead","Lead",None,2,3,False,{1:{"approve_refunds"},2:{"refund_collection"}})
        with self.assertRaises(ValueError):
            self.send()
        self.gateway.refund.assert_not_called()
        self.user.grants[2].add("approve_refunds")
        self.approve()
        self.assertEqual(self.send()["status"],"verified")
        self.assertEqual(refunds.post(self.pos,self.db,self.request["key"],self.user)["status"],"posted")
        self.gateway.refund.assert_called_once()

    def test_verified_partial_refund_posts_principal_fee_tax_once(self):
        self.approve()
        result=self.send()
        self.assertEqual(result["status"],"verified")
        self.assertEqual(self.send(),result)
        self.gateway.refund.assert_called_once()
        posted=refunds.post(self.pos,self.db,self.request["key"],self.user)
        self.assertEqual(posted["status"],"posted")
        self.assertEqual(refunds.post(self.pos,self.db,self.request["key"],self.user),posted)
        row=self.db.execute("SELECT cents,fee_cents,fee_tax_cents FROM invoice_adjustments").fetchone()
        self.assertEqual(tuple(row),(3000,90,6))

    def test_uncertain_refund_blocks_other_invoice_on_same_charge(self):
        self.gateway.refund.side_effect=GatewayUncertain("timeout")
        self.assertEqual(self.send()["status"],"uncertain")
        with self.assertRaises(ValueError):
            self.send(key="collection-refund-002",eid=8,collection_id=2,principal=1000,expected=1032)
        self.gateway.refund.assert_called_once()

    def test_partial_void_is_not_sent(self):
        self.original.update(setlstat="Queued for Capture",voidable="Y")
        with self.assertRaises(gateway_refunds.SettlementRequired):
            self.send()
        self.gateway.void.assert_not_called()
        self.gateway.refund.assert_not_called()
        self.assertIsNone(refunds.get(self.db,self.request["key"]))

    def test_fee_mismatch_is_not_sent(self):
        with self.assertRaises(ValueError):
            self.send(expected=3000)
        self.gateway.refund.assert_not_called()

    def test_full_void_plan_covers_every_invoice_and_sends_nothing(self):
        self.original.update(setlstat="Queued for Capture",voidable="Y")
        result=refunds.plan_full_void(self.db,self.gateway,self.user,1)
        self.assertEqual(result["amount_cents"],10320)
        self.assertEqual([r["amount_cents"] for r in result["allocations"]],[6192,4128])
        self.assertEqual([r["entity_id"] for r in result["allocations"]],[7,8])
        self.gateway.void.assert_not_called()
        self.gateway.refund.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM gateway_collection_refund_intents").fetchone()[0],0)

    def test_full_void_plan_rejects_incomplete_or_previously_refunded_allocations(self):
        self.original.update(setlstat="Queued for Capture",voidable="Y")
        self.db.execute("UPDATE invoice_collections SET cents=3999 WHERE id=2")
        with self.assertRaisesRegex(ValueError,"do not equal"):
            refunds.plan_full_void(self.db,self.gateway,self.user,1)
        self.db.execute("UPDATE invoice_collections SET cents=4000 WHERE id=2")
        self.db.execute("INSERT INTO invoice_adjustments(collection_id,kind,cents) VALUES(2,'refund',1)")
        with self.assertRaisesRegex(ValueError,"previously refunded"):
            refunds.plan_full_void(self.db,self.gateway,self.user,1)
        self.gateway.inquire.assert_not_called()
        self.gateway.void.assert_not_called()

    def test_full_void_plan_rejects_settled_payment(self):
        with self.assertRaisesRegex(ValueError,"not eligible"):
            refunds.plan_full_void(self.db,self.gateway,self.user,1)
        self.gateway.void.assert_not_called()

    def test_full_void_rejects_changed_allocations_even_when_total_is_unchanged(self):
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        self.db.execute('UPDATE invoice_collections SET cents=5999 WHERE id=1')
        self.db.execute('UPDATE invoice_collections SET cents=4001 WHERE id=2')
        self.db.commit()
        with self.assertRaisesRegex(ValueError,'updated invoice allocations'):
            refunds.send_batch(self.db,self.gateway,self.user,key='batch-void-test-001',collection_id=1,
                expected=10320,reason='Full cancellation',review_hash=self.batch_hash)
        self.gateway.void.assert_not_called()
        self.assertIsNone(refunds.batch_get(self.db,'batch-void-test-001'))

    def test_full_void_plan_requires_an_admin_at_the_original_location(self):
        self.user.admin=False
        with self.assertRaisesRegex(ValueError,"Administrator"):
            refunds.plan_full_void(self.db,self.gateway,self.user,1)
        self.user.admin=True
        self.db.execute("UPDATE invoice_collections SET location_id=9 WHERE id=2")
        with self.assertRaisesRegex(ValueError,"original location"):
            refunds.plan_full_void(self.db,self.gateway,self.user,1)
        self.gateway.inquire.assert_not_called()

    def test_full_void_posts_all_allocations_once(self):
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        def void(ref):
            self.original['setlstat']='Voided'
        self.gateway.void.side_effect=void
        request=dict(key='batch-void-test-001',collection_id=1,expected=10320,reason='Full cancellation',review_hash=self.batch_hash)
        result=refunds.send_batch(self.db,self.gateway,self.user,**request)
        self.assertEqual(result['status'],'verified')
        self.assertEqual(refunds.send_batch(self.db,self.gateway,self.user,**request),result)
        self.gateway.void.assert_called_once()
        posted=refunds.post_batch(self.pos,self.db,request['key'],self.user)
        self.assertEqual(posted['status'],'posted')
        self.assertEqual(refunds.post_batch(self.pos,self.db,request['key'],self.user),posted)
        amounts=self.db.execute('SELECT entity_id,cents,fee_cents,fee_tax_cents FROM invoice_adjustments ORDER BY entity_id').fetchall()
        self.assertEqual([tuple(row) for row in amounts],[(7,6000,180,12),(8,4000,120,8)])

    def test_uncertain_batch_blocks_individual_refund_and_never_resends(self):
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        self.gateway.void.side_effect=GatewayUncertain('timeout')
        request=dict(key='batch-void-test-001',collection_id=1,expected=10320,reason='Full cancellation',review_hash=self.batch_hash)
        self.assertEqual(refunds.send_batch(self.db,self.gateway,self.user,**request)['status'],'uncertain')
        self.assertEqual(refunds.send_batch(self.db,self.gateway,self.user,**request)['status'],'uncertain')
        with self.assertRaisesRegex(ValueError,'full void'):
            self.send()
        self.gateway.void.assert_called_once()
        self.gateway.refund.assert_not_called()

    def test_full_void_post_rolls_back_every_allocation_on_failure(self):
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        self.gateway.void.side_effect=lambda ref:self.original.update(setlstat='Voided')
        request=dict(key='batch-void-test-001',collection_id=1,expected=10320,reason='Full cancellation',review_hash=self.batch_hash)
        self.assertEqual(refunds.send_batch(self.db,self.gateway,self.user,**request)['status'],'verified')
        self.pos.save_version.side_effect=[None,RuntimeError('database write failed')]
        with self.assertRaises(RuntimeError):
            refunds.post_batch(self.pos,self.db,request['key'],self.user)
        self.assertEqual(self.db.execute('SELECT count(*) FROM invoice_adjustments').fetchone()[0],0)
        self.assertEqual(refunds.batch_get(self.db,request['key'])['status'],'verified')

    def test_interrupted_full_void_can_be_inquired_and_posted_without_resending(self):
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        self.gateway.void.side_effect=GatewayUncertain('response lost')
        request=dict(key='batch-void-test-001',collection_id=1,expected=10320,reason='Full cancellation',review_hash=self.batch_hash)
        self.assertEqual(refunds.send_batch(self.db,self.gateway,self.user,**request)['status'],'uncertain')
        self.original['setlstat']='Voided'
        self.assertEqual(refunds.reconcile_batch(self.db,self.gateway,request['key'],self.user)['status'],'verified')
        self.assertEqual(refunds.post_batch(self.pos,self.db,request['key'],self.user)['status'],'posted')
        self.assertEqual(self.db.execute('SELECT count(*) FROM invoice_adjustments').fetchone()[0],2)
        self.gateway.void.assert_called_once()

    def test_full_void_rejects_changed_invoice_before_posting(self):
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        self.gateway.void.side_effect=lambda ref:self.original.update(setlstat='Voided')
        request=dict(key='batch-void-test-001',collection_id=1,expected=10320,reason='Full cancellation',review_hash=self.batch_hash)
        refunds.send_batch(self.db,self.gateway,self.user,**request)
        self.db.execute('UPDATE invoice_collections SET cents=3999 WHERE id=2');self.db.commit()
        with self.assertRaisesRegex(ValueError,'allocations changed'):
            refunds.post_batch(self.pos,self.db,request['key'],self.user)
        self.assertEqual(self.db.execute('SELECT count(*) FROM invoice_adjustments').fetchone()[0],0)

    def test_full_void_rejects_tampered_allocation_evidence(self):
        import json
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        self.gateway.void.side_effect=lambda ref:self.original.update(setlstat='Voided')
        request=dict(key='batch-void-test-001',collection_id=1,expected=10320,reason='Full cancellation',review_hash=self.batch_hash)
        intent=refunds.send_batch(self.db,self.gateway,self.user,**request)
        items=json.loads(intent['allocations'])
        items[0]['principal_cents']-=1
        self.db.execute('UPDATE gateway_collection_void_batches SET allocations=? WHERE request_key=?',
                        (json.dumps(items),request['key']));self.db.commit()
        with self.assertRaisesRegex(ValueError,'evidence changed'):
            refunds.post_batch(self.pos,self.db,request['key'],self.user)
        self.assertEqual(self.db.execute('SELECT count(*) FROM invoice_adjustments').fetchone()[0],0)

    def test_full_void_recovery_is_scoped_to_original_admin_and_register(self):
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        self.gateway.void.side_effect=GatewayUncertain('response lost')
        request=dict(key='batch-void-test-001',collection_id=1,expected=10320,reason='Full cancellation',review_hash=self.batch_hash)
        refunds.send_batch(self.db,self.gateway,self.user,**request)
        other=SimpleNamespace(id=2,location=2,register=3,admin=True,username='other')
        with self.assertRaisesRegex(ValueError,'another operator'):
            refunds.reconcile_batch(self.db,self.gateway,request['key'],other)
        self.assertEqual(refunds.batch_get(self.db,request['key'])['status'],'uncertain')
        self.gateway.void.assert_called_once()

    def test_administrator_service_reviews_and_posts_full_void_once(self):
        import json
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from app import main
        self.original.update(setlstat='Queued for Capture',voidable='Y')
        self.gateway.void.side_effect=lambda ref:self.original.update(setlstat='Voided')
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/'pos.db'
            with sqlite3.connect(path) as target:
                self.db.backup(target)
            def connect():
                db=sqlite3.connect(path);db.row_factory=sqlite3.Row;return db
            self.user.must_change_password=False
            with patch.object(main,'DEMO_MODE',False),patch.object(main,'cardpointe_production_enabled',return_value=True), \
                 patch.object(main.cardpointe_settings,'lock',return_value=nullcontext()), \
                 patch.object(main,'get_rw',side_effect=connect),patch.object(main.staff,'session',return_value=self.user), \
                 patch.object(main,'production_gateway',return_value=self.gateway),patch.object(main,'now_iso',return_value='2026-12-02'), \
                 patch.object(main,'audit'),patch.object(main,'save_version'):
                preview=main.admin_collection_void_action('token',self.user,{'collection_id':1},'preview')
                self.assertEqual(json.loads(preview.body)['amount_cents'],10320)
                body={'request_key':'batch-void-test-001','collection_id':1,'expected':10320,'reason':'Full cancellation','review_hash':self.batch_hash}
                result=main.admin_collection_void_action('token',self.user,body,'submit')
                self.assertEqual(json.loads(result.body)['status'],'posted')
                replay=main.admin_collection_void_action('token',self.user,body,'submit')
                self.assertEqual(json.loads(replay.body)['status'],'posted')
            self.gateway.void.assert_called_once()
            with connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM invoice_adjustments').fetchone()[0],2)
