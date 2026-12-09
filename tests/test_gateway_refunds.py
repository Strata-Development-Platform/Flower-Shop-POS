import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from app import gateway_attempts as attempts, gateway_refunds as refunds
from app.cardpointe import GatewayUncertain

class ProductionRefundTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.db.executescript("""CREATE TABLE orders(entity_id INTEGER PRIMARY KEY,source TEXT,total_refunded REAL);
            CREATE TABLE payments(id INTEGER PRIMARY KEY,entity_id INTEGER,method TEXT,amount REAL,
                collection_location_id INTEGER,source TEXT);
            CREATE TABLE registers(id INTEGER,location_id INTEGER,active INTEGER);
            CREATE TABLE checkout_refunds(id INTEGER PRIMARY KEY,request_key TEXT UNIQUE,payment_id INTEGER,
                location_id INTEGER,register_id INTEGER,staff_id INTEGER,cents INTEGER,reason TEXT,posted_at TEXT);
            INSERT INTO orders VALUES(1,'clone',0);
            INSERT INTO payments VALUES(1,1,'credit_card',100,2,'clone');
            INSERT INTO registers VALUES(3,2,1);""")
        self.db.execute(refunds.SCHEMA)
        self.db.commit()
        self.key=attempts.prepare(self.db,checkout_key="production-test-001",provider="cardpointe",
            merchant="123",environment="production",amount_cents=10000,actor="1",context_hash="a"*64)["id"]
        attempts.claim(self.db,self.key)
        attempts.record(self.db,self.key,status="approved",retrieval_ref="123456789012")
        attempts.post(self.db,self.key,ledger_writer=lambda *_:"payments:1")
        self.user=SimpleNamespace(id=1,location=2,register=3,admin=True,username="admin")
        self.gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
        self.gateway.inquire.return_value={"merchid":"123","retref":"123456789012",
            "orderid":self.key,"respstat":"A","amount":"100.00","setlstat":"Accepted","refundable":"Y"}
        self.request=dict(key="refund-request-001",eid=1,payment_id=1,amount=2500,reason="Partial return")
        self.pos=Mock()
        self.pos.cardpointe_production_enabled.return_value=True
        self.pos.now_iso.return_value="2026-12-02"

    def send(self,**changes):
        return refunds.send(self.db,self.gateway,self.key,self.user,**{**self.request,**changes})

    def approve(self):
        original=self.gateway.inquire.return_value
        def refund(ref,amount,order_id):
            self.gateway.inquire.side_effect=lambda ref: original if ref=="123456789012" else {
                "merchid":"123","retref":"123456789013","orderid":order_id,
                "respstat":"A","amount":f"{-amount/100:.2f}","setlstat":"Queued for Capture"}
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

    def test_partial_refund_posts_exactly_once(self):
        self.approve()
        result=self.send()
        self.assertEqual(result["status"],"verified")
        self.assertEqual(self.send(),result)
        self.gateway.refund.assert_called_once()
        posted=refunds.post(self.pos,self.db,self.request["key"],self.user)
        self.assertEqual(posted["status"],"posted")
        self.assertEqual(refunds.post(self.pos,self.db,self.request["key"],self.user),posted)
        self.assertEqual(self.db.execute("SELECT total_refunded FROM orders").fetchone()[0],25)
        self.assertEqual(self.db.execute("SELECT count(*) FROM checkout_refunds").fetchone()[0],1)

    def test_sandbox_refund_requires_matching_environment_and_gate(self):
        self.db.execute("UPDATE gateway_payment_attempts SET environment='uat' WHERE id=?",(self.key,))
        self.db.commit()
        self.gateway.base='https://example-uat.cardconnect.com/cardconnect/rest/'
        self.approve()
        with self.assertRaises(ValueError):
            self.send()
        result=refunds.send(self.db,self.gateway,self.key,self.user,environment='uat',**self.request)
        self.assertEqual(result['status'],'verified')
        self.pos.cardpointe_sandbox_ledger_enabled.return_value=False
        with self.assertRaises(ValueError):
            refunds.post(self.pos,self.db,self.request['key'],self.user,environment='uat')
        self.pos.cardpointe_sandbox_ledger_enabled.return_value=True
        with self.assertRaises(ValueError):
            refunds.post(self.pos,self.db,self.request['key'],self.user)
        posted=refunds.post(self.pos,self.db,self.request['key'],self.user,environment='uat')
        self.assertEqual(posted['status'],'posted')
        self.assertEqual(self.db.execute('SELECT cents FROM checkout_refunds').fetchone()[0],2500)

    def test_uncertain_refund_blocks_second_request(self):
        self.gateway.refund.side_effect=GatewayUncertain("timeout")
        self.assertEqual(self.send()["status"],"uncertain")
        self.assertEqual(self.send()["status"],"uncertain")
        with self.assertRaises(ValueError):
            self.send(key="refund-request-002")
        self.gateway.refund.assert_called_once()

    def test_partial_void_refused(self):
        self.gateway.inquire.return_value.update(setlstat="Queued for Capture",voidable="Y")
        with self.assertRaises(refunds.SettlementRequired):
            self.send()
        self.gateway.void.assert_not_called()
        self.gateway.refund.assert_not_called()
        self.assertIsNone(refunds.get(self.db,self.request["key"]))

    def test_settlement_required_has_safe_operator_message(self):
        import json
        from unittest.mock import patch
        from app import main
        body={"request_key":"refund-request-001","payment_id":1,"cents":2500,"reason":"Return"}
        with patch.object(main,"DEMO_MODE",False), patch.object(main,"cardpointe_production_enabled",return_value=True), \
             patch.object(main.order_refunds,"validate_request",side_effect=refunds.SettlementRequired()):
            result=main.save_gateway_order_refund(1,self.user,"session",body,None)
        self.assertEqual(result.status_code,409)
        message=json.loads(result.body)["error"]
        self.assertIn("Wait for settlement",message)
        self.assertIn("No refund was sent",message)
        self.assertEqual(json.loads(result.body)["refund_status"],"not_sent")
        self.assertEqual(json.loads(result.body)["request_key"],body["request_key"])

    def test_other_refund_errors_do_not_claim_no_refund_was_sent(self):
        import json
        from unittest.mock import patch
        from app import main
        body={"request_key":"refund-request-001","payment_id":1,"cents":2500,"reason":"Return"}
        with patch.object(main,"DEMO_MODE",False), patch.object(main,"cardpointe_production_enabled",return_value=True), \
             patch.object(main.order_refunds,"validate_request",side_effect=ValueError()):
            result=main.save_gateway_order_refund(1,self.user,"session",body,None)
        self.assertIn("outcome could not be confirmed",json.loads(result.body)["error"])

    def test_excess_refund_refused(self):
        with self.assertRaises(ValueError):
            self.send(amount=10001)
        self.gateway.refund.assert_not_called()

    def test_post_failure_rolls_back(self):
        self.approve()
        self.send()
        self.pos.save_version.side_effect=RuntimeError("database write failed")
        with self.assertRaises(RuntimeError):
            refunds.post(self.pos,self.db,self.request["key"],self.user)
        self.assertEqual(refunds.get(self.db,self.request["key"])["status"],"verified")
        self.assertEqual(self.db.execute("SELECT count(*) FROM checkout_refunds").fetchone()[0],0)
        self.assertEqual(self.db.execute("SELECT total_refunded FROM orders").fetchone()[0],0)
