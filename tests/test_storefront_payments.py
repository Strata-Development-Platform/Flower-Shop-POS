import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from app import storefront_payments as payments, gateway_attempts

class StorefrontPaymentQuoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory())
        self.path=Path(self.tmp)/'pos.db'
        with self.connect() as db:
            payments.migrate(db)
            gateway_attempts.initialize(db)
            from app import inventory_reservations
            inventory_reservations.migrate(db)
        self.user=SimpleNamespace(id=7,location=2,register=3)
        self.pos=SimpleNamespace(SECRET=b'synthetic-secret',get_rw=self.connect,get_db=self.connect)
        self.enterContext(patch.object(payments,'enabled',return_value=True))
        self.operator=self.enterContext(patch.object(payments,'operator',return_value=self.user))
        self.checkout=self.enterContext(patch.object(payments,'server_checkout',return_value=(
            {'items':[{'name':'synthetic flowers'}]}, {'subtotal_cents':1000,'tax_cents':0,'amount_cents':1000})))
    def connect(self):
        db=sqlite3.connect(self.path);db.row_factory=sqlite3.Row;return db

    def test_quote_rechecks_product_price_and_stock_before_new_payment(self):
        self.pos.storefront=SimpleNamespace(live_enabled=lambda db: True)
        from app import financials
        self.pos.financials=financials
        item={"sku":"VASE", "availability":"available", "order_url":"", "price_cents":1000,
              "sizes":[{"name":"Deluxe", "price":"15.00"}]}
        body={"items":[{"sku":"VASE", "variant":"", "price":"10.00", "qty":1}]}
        with self.connect() as db:
            db.execute("CREATE TABLE storefront(id INTEGER PRIMARY KEY,published TEXT)")
            db.execute("CREATE TABLE catalog(sku TEXT PRIMARY KEY,stock_quantity INTEGER)")
            db.execute("INSERT INTO catalog VALUES('VASE',1)")
            db.execute("INSERT INTO storefront VALUES(1,?)", (json.dumps({"products":[item]}),))
            self.assertTrue(payments.quote_matches_catalog(self.pos,db,body))
            item["availability"]="sold-out"
            db.execute("UPDATE storefront SET published=?", (json.dumps({"products":[item]}),))
            self.assertFalse(payments.quote_matches_catalog(self.pos,db,body))
            item["availability"]="available"; item["price_cents"]=1200
            db.execute("UPDATE storefront SET published=?", (json.dumps({"products":[item]}),))
            self.assertFalse(payments.quote_matches_catalog(self.pos,db,body))
            body["items"][0].update(variant="Deluxe",price="15.00")
            self.assertTrue(payments.quote_matches_catalog(self.pos,db,body))
            body["items"][0]["qty"] = 2
            self.assertFalse(payments.quote_matches_catalog(self.pos,db,body))
            db.execute("UPDATE catalog SET stock_quantity=-1 WHERE sku='VASE'")
            body["items"][0]["qty"] = 1000
            self.assertTrue(payments.quote_matches_catalog(self.pos,db,body))

    def test_stale_quote_never_reaches_gateway(self):
        import asyncio
        from contextlib import nullcontext
        from app import financials
        self.pos.storefront=SimpleNamespace(live_enabled=lambda db: True)
        self.pos.financials=financials
        self.pos.CARDPOINTE_CONFIG='synthetic'
        self.pos.cardpointe_settings=SimpleNamespace(lock=lambda _:nullcontext())
        self.pos.production_gateway=Mock()
        self.checkout.return_value=({'items':[{'sku':'VASE','variant':'','price':'10.00'}]},
                                    {'subtotal_cents':1000,'tax_cents':0,'amount_cents':1000})
        quote=json.loads(payments.create_quote(self.pos,{},'192.0.2.1').body)
        with self.connect() as db:
            db.execute("CREATE TABLE storefront(id INTEGER PRIMARY KEY,published TEXT)")
            db.execute("INSERT INTO storefront VALUES(1,?)", (json.dumps({"products":[{"sku":"VASE", "availability":"sold-out", "order_url":"", "price_cents":1000, "sizes":[]}]}),))
        result=asyncio.run(payments.submit(self.pos,None,quote['request_key'],quote['secret'],'synthetic-token','1230'))
        self.assertEqual(result.status_code,409)
        self.pos.production_gateway.assert_not_called()

    def test_uncertain_payment_retains_stock_until_outcome_resolved(self):
        from app import inventory_reservations
        key='a'*32
        with self.connect() as db:
            db.execute("CREATE TABLE catalog(sku TEXT PRIMARY KEY,stock_quantity INTEGER,stock_status TEXT)")
            db.execute("INSERT INTO catalog VALUES('VASE',1,'in-stock')")
            inventory_reservations.reserve(db, 'card:'+key, {'VASE':1})
            db.execute("""INSERT INTO gateway_payment_attempts(id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
                       VALUES('attempt',?,'cardpointe','merchant','production',1000,'7',?,'uncertain','now','now')""", (key, 'a'*64))
        payments.release_unstarted_stock(self.pos,key)
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ('card:'+key,)).fetchone()[0], 'reserved')
            db.execute("UPDATE gateway_payment_attempts SET status='declined' WHERE id='attempt'")
        payments.release_unstarted_stock(self.pos,key)
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ('card:'+key,)).fetchone()[0], 'released')

    def test_new_payment_holds_stock_before_gateway_and_releases_if_not_started(self):
        import asyncio
        from contextlib import nullcontext
        from fastapi.responses import JSONResponse
        from app import financials
        self.pos.storefront=SimpleNamespace(live_enabled=lambda db: True)
        self.pos.financials=financials
        self.pos.CARDPOINTE_CONFIG='synthetic'
        self.pos.cardpointe_settings=SimpleNamespace(lock=lambda _:nullcontext())
        self.pos.production_gateway=Mock(return_value=SimpleNamespace(merchant_id='merchant'))
        self.checkout.return_value=({'items':[{'sku':'VASE','variant':'','price':'10.00','qty':1}]},
                                    {'subtotal_cents':1000,'tax_cents':0,'amount_cents':1000})
        quote=json.loads(payments.create_quote(self.pos,{},'192.0.2.1').body)
        with self.connect() as db:
            db.execute("CREATE TABLE storefront(id INTEGER PRIMARY KEY,published TEXT)")
            db.execute("CREATE TABLE catalog(sku TEXT PRIMARY KEY,stock_quantity INTEGER,stock_status TEXT)")
            db.execute("INSERT INTO catalog VALUES('VASE',1,'in-stock')")
            db.execute("INSERT INTO storefront VALUES(1,?)", (json.dumps({'products':[{'sku':'VASE','availability':'available','order_url':'','price_cents':1000,'sizes':[]}]}),))
        async def preflight_failure(*args, **kwargs):
            with self.connect() as db:
                self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ('card:'+quote['request_key'],)).fetchone()[0], 'reserved')
            return JSONResponse({'error':'not started'}, status_code=409)
        self.pos.gateway_production=SimpleNamespace(complete_order=preflight_failure)
        result=asyncio.run(payments.submit(self.pos,None,quote['request_key'],quote['secret'],'synthetic-token','1230'))
        self.assertEqual(result.status_code,409)
        with self.connect() as db:
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ('card:'+quote['request_key'],)).fetchone()[0], 'released')
    def test_client_limit_rejects_fifth_quote_before_checkout_calculation(self):
        for _ in range(4):
            self.assertEqual(payments.create_quote(self.pos,{},'192.0.2.1').status_code,200)
        rejected=payments.create_quote(self.pos,{},'192.0.2.1')
        self.assertEqual(rejected.status_code,429)
        self.assertEqual(self.checkout.call_count,4)
        self.assertEqual(self.operator.call_count,4)
        self.assertEqual(payments.create_quote(self.pos,{},'192.0.2.2').status_code,200)
    def test_global_limit_rejects_distributed_quotes_before_checkout_calculation(self):
        for i in range(40):
            self.assertEqual(payments.create_quote(self.pos,{},f'192.0.2.{i}').status_code,200)
        self.assertEqual(payments.create_quote(self.pos,{},'198.51.100.1').status_code,429)
        self.assertEqual(self.checkout.call_count,40)
    def test_client_limit_expires_without_retaining_payment_tokens(self):
        with patch.object(payments.time,'time',return_value=1000):
            for _ in range(4):
                self.assertEqual(payments.create_quote(self.pos,{},'192.0.2.1').status_code,200)
            self.assertEqual(payments.create_quote(self.pos,{},'192.0.2.1').status_code,429)
        with patch.object(payments.time,'time',return_value=1901):
            self.assertEqual(payments.create_quote(self.pos,{},'192.0.2.1').status_code,200)
        with self.connect() as db:
            columns=[row[1] for row in db.execute('PRAGMA table_info(storefront_payment_sessions)')]
        self.assertNotIn('token',columns)
    def test_invalid_or_disabled_quotes_never_calculate_checkout(self):
        self.assertEqual(payments.create_quote(self.pos,[], '192.0.2.1').status_code,400)
        with patch.object(payments,'enabled',return_value=False):
            self.assertEqual(payments.create_quote(self.pos,{},'192.0.2.1').status_code,403)
        self.checkout.assert_not_called()
    def test_status_requires_secret_and_detects_changed_checkout(self):
        quote=json.loads(payments.create_quote(self.pos,{},'192.0.2.1').body)
        status=payments.read_status(self.pos,quote['request_key'],quote['secret'])
        self.assertEqual(json.loads(status.body)['status'],'ready')
        self.assertNotIn('synthetic flowers',status.body.decode())
        with self.assertRaises(LookupError):
            payments.read_status(self.pos,quote['request_key'],'x'*43)
        with self.connect() as db:
            db.execute("UPDATE storefront_payment_sessions SET checkout='{}' WHERE request_key=?",(quote['request_key'],))
        with self.assertRaisesRegex(ValueError,'evidence changed'):
            payments.read_status(self.pos,quote['request_key'],quote['secret'])

    def test_posted_confirmation_requires_secret_and_matching_persisted_payment(self):
        quote=json.loads(payments.create_quote(self.pos,{},'192.0.2.1').body)
        key=quote['request_key']
        with self.connect() as db:
            db.executescript("""CREATE TABLE checkout_requests(request_key TEXT,staff_id INTEGER,location_id INTEGER,register_id INTEGER,response TEXT);
                CREATE TABLE orders(entity_id INTEGER,increment_id TEXT);
                CREATE TABLE payments(id INTEGER,entity_id INTEGER,method TEXT,amount REAL,paid_at TEXT,collection_location_id INTEGER,register_id INTEGER);
                INSERT INTO orders VALUES(9,'100-Web');
                INSERT INTO payments VALUES(4,9,'credit_card',10.00,'2026-12-03',2,3);""")
            db.commit()
            attempt=gateway_attempts.reserve_production(db,checkout_key=key,merchant='123',amount_cents=1000,
                actor='7',context_hash='a'*64)
            gateway_attempts.claim(db,attempt['id'])
            gateway_attempts.record(db,attempt['id'],status='approved',retrieval_ref='12345')
            gateway_attempts.post(db,attempt['id'],ledger_writer=lambda *_:'payments:4')
            db.execute('INSERT INTO checkout_requests VALUES(?,?,?,?,?)',
                       (key,7,2,3,json.dumps({'ok':True,'entity_id':9,'increment_id':'100-Web'})))
        result=payments.read_status(self.pos,key,quote['secret'])
        payload=json.loads(result.body)
        self.assertEqual(result.headers['cache-control'],'no-store')
        self.assertEqual(payload['confirmation'],{'order_number':'100-Web','amount_cents':1000,'payment_method':'credit_card'})
        self.assertNotIn('synthetic flowers',result.body.decode())
        with self.assertRaises(LookupError):payments.read_status(self.pos,key,'x'*43)
        with self.connect() as db:db.execute('UPDATE payments SET amount=11 WHERE id=4')
        with self.assertRaisesRegex(ValueError,'does not match'):
            payments.read_status(self.pos,key,quote['secret'])
        with self.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM gateway_payment_attempts').fetchone()[0],'posted')

    def test_submit_limit_is_atomic_across_connections_and_expires(self):
        from concurrent.futures import ThreadPoolExecutor
        def attempt(_):
            with self.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                try:
                    payments.reserve_submit(db,'a'*32,1800)
                    return True
                except payments.SubmitRateLimited:
                    return False
        with ThreadPoolExecutor(max_workers=10) as executor:
            self.assertEqual(sum(executor.map(attempt,range(20))),6)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            payments.reserve_submit(db,'a'*32,2700)
            self.assertEqual(db.execute('SELECT attempts FROM storefront_payment_submit_limits WHERE window=3').fetchone()[0],1)

    def test_submit_limit_checks_secret_before_consuming_capacity(self):
        import asyncio
        from contextlib import nullcontext
        with patch.object(payments.time,'time',return_value=1800):
            quote=json.loads(payments.create_quote(self.pos,{},'192.0.2.1').body)
            self.pos.CARDPOINTE_CONFIG='synthetic'
            self.pos.cardpointe_settings=SimpleNamespace(lock=lambda _:nullcontext())
            self.pos.production_gateway=Mock(return_value=Mock())
            for _ in range(8):
                result=asyncio.run(payments.submit(self.pos,None,quote['request_key'],'x'*43,None,None))
                self.assertEqual(result.status_code,404)
            for _ in range(6):
                result=asyncio.run(payments.submit(self.pos,None,quote['request_key'],quote['secret'],None,None))
                self.assertEqual(result.status_code,400)
            result=asyncio.run(payments.submit(self.pos,None,quote['request_key'],quote['secret'],None,None))
            self.assertEqual(result.status_code,429)
            self.assertNotIn(quote['secret'],result.body.decode())
            self.assertEqual(self.pos.production_gateway.call_count,6)

