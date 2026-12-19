import sqlite3
import unittest
from unittest.mock import Mock

from app import cardpointe, gateway_attempts, gateway_production

class StorefrontOriginTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        gateway_attempts.initialize(self.db)
        self.db.execute("CREATE TABLE storefront_payment_sessions(request_key TEXT PRIMARY KEY)")
        self.db.execute("INSERT INTO storefront_payment_sessions VALUES ('storefront-test-001')")
        self.db.commit()
        self.preflight={"ok":True,"charged":False,"saved":False,"checkout_key":"storefront-test-001",
                        "amount_cents":100,"context_hash":"a"*64}
        self.gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
        self.gateway.authorize.return_value={"merchid":"123","retref":"123456789012"}
        def inquiry(ref):
            key=self.db.execute("SELECT id FROM gateway_payment_attempts").fetchone()[0]
            return {"merchid":"123","retref":ref,"orderId":key,"respstat":"A",
                    "amount":"1.00","setlstat":"Queued for Capture"}
        self.gateway.inquire.side_effect=inquiry
        self.billing={"name":"Cardholder","address":"1 Billing St","city":"Sample",
                      "region":"VA","postal":"23181","country":"US"}

    def test_storefront_origin_is_bound_to_session_and_not_resent(self):
        row=gateway_production.reserve_and_authorize(self.db,self.gateway,self.preflight,
            actor="1",token="9000000000000000",expiry="1230",staff_guard=False,ecommerce=True,billing=self.billing)
        self.assertEqual(row["status"],"approved")
        self.assertIs(self.gateway.authorize.call_args.kwargs["ecommerce"],True)
        self.assertEqual(self.gateway.authorize.call_args.kwargs["billing"],self.billing)
        again=gateway_production.reserve_and_authorize(self.db,self.gateway,self.preflight,
            actor="1",token="9000000000000000",expiry="1230",staff_guard=False,ecommerce=True,billing=self.billing)
        self.assertEqual(again["id"],row["id"])
        self.gateway.authorize.assert_called_once()

    def test_origin_mismatch_is_rejected_before_reserving_or_sending(self):
        for key,ecommerce in [("storefront-test-001",False),("staff-checkout-001",True)]:
            with self.subTest(key=key):
                with self.assertRaisesRegex(ValueError,"origin"):
                    gateway_production.reserve_and_authorize(self.db,self.gateway,
                        {**self.preflight,"checkout_key":key},actor="1",token="9000000000000000",
                        expiry="1230",ecommerce=ecommerce,billing=self.billing if ecommerce else None)
        self.gateway.authorize.assert_not_called()
        self.assertEqual(self.db.execute("SELECT count(*) FROM gateway_payment_attempts").fetchone()[0],0)

    def test_gateway_payload_explicitly_marks_only_ecommerce(self):
        gateway=cardpointe.CardPointe("example-uat","123","user","password")
        gateway._request=Mock(return_value={})
        params=dict(token="9000000000000000",cents=100,order_id="test-reference",expiry="1230")
        gateway.authorize(**params)
        self.assertNotIn("ecomind",gateway._request.call_args.args[1])
        gateway.authorize(**params,ecommerce=True)
        self.assertEqual(gateway._request.call_args.args[1]["ecomind"],"E")
        with self.assertRaises(ValueError):
            gateway.authorize(**params,ecommerce="E")


class StorefrontSubmitOriginTests(unittest.TestCase):
    def test_public_checkout_selects_ecommerce_origin(self):
        import asyncio
        import json
        from contextlib import nullcontext
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from app import storefront_payments as payments, inventory_reservations, financials

        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"pos.db"
            def connect():
                db=sqlite3.connect(path)
                db.row_factory=sqlite3.Row
                return db
            with connect() as db:
                payments.migrate(db)
                gateway_attempts.initialize(db)
                db.execute("CREATE TABLE catalog(sku TEXT PRIMARY KEY,stock_quantity INTEGER,stock_status TEXT,disabled INTEGER DEFAULT 0)")
                db.execute("INSERT INTO catalog VALUES('FLOWERS',3,'in-stock',0)")
                inventory_reservations.migrate(db)
                db.execute("CREATE TABLE storefront(id INTEGER PRIMARY KEY,published TEXT)")
                db.execute("INSERT INTO storefront VALUES(1,?)", (json.dumps({'products':[{'sku':'FLOWERS','availability':'available','order_url':'','price_cents':100,'sizes':[]}]}),))
            user=SimpleNamespace(id=7,location=2,register=3)
            billing={"name":"Cardholder","address":"1 Billing St","city":"Sample",
                     "region":"VA","postal":"23181","country":"US"}
            complete=AsyncMock(return_value={"ok":True})
            pos=SimpleNamespace(SECRET=b"synthetic",get_rw=connect,get_db=connect,
                CARDPOINTE_CONFIG="synthetic",cardpointe_settings=SimpleNamespace(lock=lambda _:nullcontext()),
                cardpointe_storefront_activation_status=lambda:{"site":"example","merchant_id":"123"},
                production_gateway=Mock(return_value=Mock(merchant_id="123")),
                storefront=SimpleNamespace(live_enabled=lambda db:True),financials=financials,
                gateway_production=SimpleNamespace(complete_order=complete))
            with patch.object(payments,"enabled",return_value=True), \
                 patch.object(payments,"operator",return_value=user), \
                 patch.object(payments,"server_checkout",return_value=(
                     {"items":[{"name":"flowers","sku":"FLOWERS","qty":1,"price":"1.00","variant":""}],
                      "gateway_billing":billing},
                     {"subtotal_cents":100,"tax_cents":0,"amount_cents":100})), \
                 patch.object(payments,"read_status",return_value={"status":"posted"}):
                quote=json.loads(payments.create_quote(pos,{},"192.0.2.1").body)
                result=asyncio.run(payments.submit(pos,None,quote["request_key"],quote["secret"],
                    "9000000000000000","1230"))
            self.assertEqual(result,{"status":"posted"})
            self.assertIs(complete.await_args.kwargs["ecommerce"],True)
            self.assertEqual(complete.await_args.kwargs["billing"],billing)
