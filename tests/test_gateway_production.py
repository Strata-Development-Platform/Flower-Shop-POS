import sqlite3
import unittest
from unittest.mock import Mock
from app import gateway_attempts as attempts, gateway_production as production
from app.cardpointe import GatewayUncertain

class ProductionTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.db.execute("CREATE TABLE checkout_requests(request_key TEXT PRIMARY KEY)")
        self.db.execute("CREATE TABLE account_collection_requests(request_key TEXT PRIMARY KEY)")
        self.db.commit()
        self.gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
        self.preflight={"ok":True,"charged":False,"saved":False,"checkout_key":"production-test-001","amount_cents":1000,"context_hash":"a"*64}
        self.token="9000000000000000"

    def pay(self,**kw):
        return production.reserve_and_authorize(self.db,self.gateway,self.preflight,**dict(actor="1",token=self.token,expiry="0129",**kw))

    def test_reserve_without_charge(self):
        row=production.reserve_and_authorize(self.db,self.gateway,self.preflight,actor="1")
        self.assertEqual(row["status"],"pending")
        self.gateway.authorize.assert_not_called()

    def test_retry_after_timeout_never_resends(self):
        self.gateway.authorize.side_effect=GatewayUncertain("network")
        first=self.pay()
        self.assertEqual(first["status"],"uncertain")
        self.assertEqual(self.pay()["id"],first["id"])
        self.gateway.authorize.assert_called_once()

    def test_other_checkout_cannot_charge_while_staff_payment_is_uncertain(self):
        self.gateway.authorize.side_effect=GatewayUncertain("network")
        self.assertEqual(self.pay()["status"],"uncertain")
        other={**self.preflight,"checkout_key":"production-test-002"}
        with self.assertRaises(attempts.StaffPaymentUnresolved):
            production.reserve_and_authorize(self.db,self.gateway,other,actor="1",token=self.token,expiry="0129")
        self.gateway.authorize.assert_called_once()

    def test_uat_endpoint_rejected(self):
        self.gateway.base="https://example-uat.cardconnect.com/cardconnect/rest/"
        with self.assertRaises(ValueError):
            self.pay()
        self.gateway.authorize.assert_not_called()

    def test_existing_native_checkout_rejected(self):
        self.db.execute("INSERT INTO account_collection_requests VALUES(?)",(self.preflight["checkout_key"],))
        self.db.commit()
        with self.assertRaises(ValueError):
            self.pay()
        self.gateway.authorize.assert_not_called()

    def test_actor_and_amount_cannot_change(self):
        production.reserve_and_authorize(self.db,self.gateway,self.preflight,actor="1")
        for actor,amount in (("2",1000),("1",1100)):
            with self.assertRaises(ValueError):
                production.reserve_and_authorize(self.db,self.gateway,{**self.preflight,"amount_cents":amount},actor=actor)
        self.gateway.authorize.assert_not_called()

    def test_reconstructed_checkout_must_match_original_context(self):
        row=production.reserve_and_authorize(self.db,self.gateway,self.preflight,actor="1")
        attempts.claim(self.db,row["id"])
        attempts.record(self.db,row["id"],status="approved",retrieval_ref="123456789012")
        changed={**self.preflight,"context_hash":"b"*64}
        with self.assertRaises(ValueError):
            production.reserve_and_authorize(self.db,self.gateway,changed,actor="1")
        self.gateway.authorize.assert_not_called()

    def test_declined_reference_never_reused(self):
        row=production.reserve_and_authorize(self.db,self.gateway,self.preflight,actor="1")
        attempts.claim(self.db,row["id"])
        attempts.record(self.db,row["id"],status="declined",retrieval_ref="123456789012")
        self.assertEqual(self.pay()["status"],"declined")
        self.gateway.authorize.assert_not_called()

    def test_counted_stock_is_held_atomically_before_gateway_send(self):
        from app import inventory_reservations as inventory
        self.db.execute("CREATE TABLE catalog(sku TEXT PRIMARY KEY,stock_quantity INTEGER,stock_status TEXT)")
        self.db.execute("INSERT INTO catalog VALUES('ROSE',2,'in-stock')")
        inventory.migrate(self.db)
        self.db.commit()
        self.gateway.authorize.side_effect=GatewayUncertain("network")
        row=self.pay(on_reserve=lambda db,stamp: inventory.reserve_pos_checkout(db,self.preflight['checkout_key'],[{'sku':'ROSE','qty':'2'}]))
        self.assertEqual(row['status'],'uncertain')
        self.assertEqual(self.db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ('card:'+self.preflight['checkout_key'],)).fetchone()[0], 'reserved')
        self.db.execute('BEGIN IMMEDIATE')
        with self.assertRaisesRegex(ValueError,'Not enough'):
            inventory.reserve(self.db,'other-order',{'ROSE':1})
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT stock_quantity FROM catalog WHERE sku='ROSE'").fetchone()[0],2)

    def test_insufficient_stock_prevents_gateway_authorization(self):
        from app import inventory_reservations as inventory
        self.db.execute("CREATE TABLE catalog(sku TEXT PRIMARY KEY,stock_quantity INTEGER,stock_status TEXT)")
        self.db.execute("INSERT INTO catalog VALUES('ROSE',1,'in-stock')")
        inventory.migrate(self.db)
        self.db.commit()
        with self.assertRaisesRegex(ValueError,'Not enough'):
            self.pay(on_reserve=lambda db,stamp: inventory.reserve_pos_checkout(db,self.preflight['checkout_key'],[{'sku':'ROSE','qty':'2'}]))
        self.gateway.authorize.assert_not_called()
        self.assertEqual(self.db.execute('SELECT count(*) FROM gateway_payment_attempts').fetchone()[0],0)


class ProductionOrderTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_service_does_not_call_checkout(self):
        pos=Mock()
        pos.cardpointe_production_enabled.return_value=False
        result=await production.complete_order(pos,None,{},gateway=Mock(),actor="1")
        self.assertEqual(result.status_code,403)
        pos.create_order_body.assert_not_called()

    async def test_concurrent_checkout_reports_original_reference_without_sending(self):
        import json
        from unittest.mock import AsyncMock
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"pos.db"
            def connect(): return sqlite3.connect(path)
            db=connect();attempts.initialize(db);db.commit()
            attempts.reserve_production(db,checkout_key="production-test-001",merchant="123",
                amount_cents=1000,actor="1",context_hash="a"*64)
            db.close()
            pos=Mock(get_db=connect,get_rw=connect)
            pos.cardpointe_production_enabled.return_value=True
            preflight={"ok":True,"charged":False,"saved":False,"checkout_key":"production-test-002",
                "amount_cents":1000,"context_hash":"b"*64}
            pos.create_order_body=AsyncMock(return_value=preflight)
            gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
            result=await production.complete_order(pos,None,{"request_key":"production-test-002",
                "payment":{"method":"credit_card"}},gateway=gateway,actor="1",
                token="9000000000000000",expiry="0129")
            self.assertEqual(result.status_code,409)
            evidence=json.loads(result.body)
            self.assertEqual(evidence["prior_reference"],"production-test-001")
            self.assertEqual(evidence["request_key"],"production-test-002")
            self.assertEqual(evidence["code"],"prior_payment_unresolved")
            gateway.authorize.assert_not_called()

    async def test_authorized_order_uses_existing_checkout_adapter(self):
        from unittest.mock import AsyncMock
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"pos.db"
            def connect():
                return sqlite3.connect(path)
            db=connect()
            attempts.initialize(db)
            db.commit()
            db.close()
            pos=Mock(get_db=connect,get_rw=connect)
            pos.cardpointe_production_enabled.return_value=True
            preflight={"ok":True,"charged":False,"saved":False,"checkout_key":"production-test-001","amount_cents":1000,"context_hash":"a"*64}
            body={"request_key":preflight["checkout_key"],"payment":{"method":"credit_card"}}
            pos.create_order_body=AsyncMock(side_effect=[preflight,{"entity_id":1}])
            gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
            def authorize(**kwargs):
                gateway.inquire.return_value={"merchid":"123","orderid":kwargs["order_id"],
                    "retref":"123456789012","respstat":"A","amount":"10.00","setlstat":"Queued for Capture"}
                return {"merchid":"123","retref":"123456789012"}
            gateway.authorize.side_effect=authorize
            result=await production.complete_order(pos,None,body,gateway=gateway,actor="1",
                token="9000000000000000",expiry="0129")
            self.assertEqual(result,{"entity_id":1})
            gateway.authorize.assert_called_once()
            self.assertTrue(pos.create_order_body.await_args_list[0].kwargs["gateway_preflight"])
            self.assertTrue(pos.create_order_body.await_args_list[1].kwargs["approved_gateway_attempt"])


class ProductionCollectionTests(unittest.TestCase):
    def test_disabled_service_does_not_inquire_or_post(self):
        pos=Mock()
        pos.cardpointe_production_enabled.return_value=False
        preflight=Mock()
        post=Mock()
        result=production.complete_collection(pos,Mock(),1,{},Mock(),preflight=preflight,post_collection=post)
        self.assertEqual(result.status_code,403)
        preflight.assert_not_called()
        post.assert_not_called()

    def test_verified_collection_passes_single_attempt_to_native_adapter(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from types import SimpleNamespace
        from app import gateway_recovery_drafts
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"pos.db"
            def connect():
                return sqlite3.connect(path)
            db=connect()
            attempts.initialize(db)
            db.execute(gateway_recovery_drafts.SCHEMA)
            db.commit()
            db.close()
            pos=Mock(get_db=connect,get_rw=connect)
            pos.cardpointe_production_enabled.return_value=True
            checked={"ok":True,"charged":False,"saved":False,"checkout_key":"production-test-001","amount_cents":1030,"context_hash":"a"*64}
            body={"method":"credit_card","request_key":checked["checkout_key"]}
            preflight=Mock(return_value=checked)
            post=Mock(return_value={"collection_id":1})
            gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
            def authorize(**kwargs):
                gateway.inquire.return_value={"merchid":"123","orderid":kwargs["order_id"],
                    "retref":"123456789012","respstat":"A","amount":"10.30","setlstat":"Queued for Capture"}
                return {"merchid":"123","retref":"123456789012"}
            gateway.authorize.side_effect=authorize
            user=SimpleNamespace(id=1,allows=lambda permission:permission=="collect")
            secret=b'synthetic-test-secret-1234567890'
            def save(db,stamp):
                gateway_recovery_drafts.put(db,secret,key=body["request_key"],actor="1",location=2,register=3,
                    kind="collection",body={"request_key":body["request_key"],"customer_id":"5","checkout":body},created_at=stamp)
            result=production.complete_collection(pos,gateway,5,body,user,preflight=preflight,
                post_collection=post,token="9000000000000000",expiry="0129",on_reserve=save)
            self.assertEqual(result,{"collection_id":1})
            self.assertEqual(gateway.authorize.call_count,1)
            self.assertTrue(post.call_args.kwargs["approved_gateway_attempt"])
            with connect() as db:
                saved=gateway_recovery_drafts.get(db,secret,key=body["request_key"],actor="1",location=2,register=3)
                self.assertEqual(saved["body"]["checkout"],body)
