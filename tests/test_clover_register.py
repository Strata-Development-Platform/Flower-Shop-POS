import sqlite3
import unittest
from types import SimpleNamespace
from app import clover_cloud as clover


class CloverRegisterTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE checkout_requests(request_key)")
        self.db.execute("CREATE TABLE gateway_payment_attempts(checkout_key)")
        self.user = SimpleNamespace(id=4, location=1, register=3)
        self.config = clover.Terminal("sandbox","SHOP","DEVICE","/token","","")
        self.quote = dict(checkout_key="checkout-1", context_hash="hash", amount_cents=1250)
        self.sale, self.new = clover.reserve(self.db,self.user,self.config,self.quote,{"method":"credit_card"})

    def test_retry_and_terminal_lock(self):
        sale, new = clover.reserve(self.db,self.user,self.config,self.quote,{})
        self.assertTrue(self.new)
        self.assertFalse(new)
        self.assertEqual(sale["external_id"], self.sale["external_id"])
        with self.assertRaises(sqlite3.IntegrityError):
            clover.reserve(self.db,self.user,self.config,dict(self.quote, checkout_key="checkout-2"),{})
        with self.assertRaises(ValueError):
            clover.reserve(self.db,self.user,self.config,dict(self.quote, amount_cents=1),{})

    def test_exact_payment_only(self):
        p = dict(id="ABCD123456789",externalPaymentId=self.sale["external_id"],amount=1250,result="SUCCESS")
        self.assertEqual(clover.outcome({"payment":p},self.sale),("approved",p["id"]))
        for override in ({"amount":1},{"tipAmount":16},{"offline":True},{"externalPaymentId":"other"},{"voided":True}):
            self.assertEqual(clover.outcome({"payment":dict(p,**override)},self.sale)[0],"pending")
        self.assertEqual(clover.outcome({"issues":{"duplicate":{}},"payment":p},self.sale)[0],"pending")

    def test_link_requires_approval_and_matching_ledger(self):
        self.db.execute("CREATE TABLE payments(id,entity_id,method,amount,collection_location_id,register_id)")
        self.db.execute("INSERT INTO payments VALUES(7,12,'credit_card',12.50,1,3)")
        with self.assertRaises(ValueError):
            clover.link(self.db,"checkout-1",12)
        self.db.execute("UPDATE clover_sales SET state='approved'")
        self.assertTrue(clover.validate(self.db,self.quote,self.user))
        clover.link(self.db,"checkout-1",12)
        self.assertEqual(tuple(self.db.execute("SELECT state,payment_id FROM clover_sales").fetchone()),("posted",7))

    def test_cloud_and_lan_recover_by_reading_original_payment(self):
        import json
        from unittest.mock import MagicMock, patch
        for config in (self.config, self.config._replace(host="terminal.local",ca_file="/clover-ca")):
            conn = MagicMock()
            conn.getresponse.return_value.status = 200
            conn.getresponse.return_value.read.return_value = b'{}'
            with patch.object(clover.Path,"read_text",return_value="secret"), \
                    patch.object(clover.ssl,"create_default_context") as tls, \
                    patch.object(clover.http.client,"HTTPSConnection",return_value=conn) as connect:
                clover.exchange(config,self.sale,True)
                method,path,body,headers = conn.request.call_args.args
                self.assertEqual((method,path),("POST","/connect/v1/payments"))
                self.assertEqual(json.loads(body)["amount"],1250)
                self.assertEqual(headers["Idempotency-Key"],self.sale["external_id"])
                clover.exchange(config,self.sale,False)
                self.assertEqual(conn.request.call_args.args[:3],
                    ("GET","/connect/v1/payments/external/"+self.sale["external_id"],None))
                if config.host:
                    tls.assert_called_with(cafile="/clover-ca")
                    connect.assert_called_with("terminal.local",12346,context=tls.return_value,timeout=150)
                else:
                    connect.assert_called_with("apisandbox.dev.clover.com",timeout=150)

    def test_usb_command_bound_to_pairing_and_recovery_never_reissues_sale(self):
        from app import clover_usb
        usb = dict(terminal_id="desk",device_hash="paired")
        external = self.sale["external_id"]
        clover_usb.enqueue(self.db,self.sale,"desk","remote.app","paired")
        self.assertIsNone(clover_usb.claim(self.db,dict(usb,device_hash="other")))
        self.assertEqual(clover_usb.claim(self.db,usb)["action"],"sale")
        self.assertIsNone(clover_usb.claim(self.db,usb))
        self.db.execute("UPDATE clover_usb_jobs SET next_check=0")
        self.assertEqual(clover_usb.claim(self.db,usb)["action"],"lookup")
        reply = dict(id=external,state="approved",amount=1250,payment="ABCD123456789")
        with self.assertRaises(ValueError):
            clover_usb.complete(self.db,dict(usb,terminal_id="other"),reply)
        with self.assertRaises(ValueError):
            clover_usb.complete(self.db,usb,dict(reply,amount=1))
        clover_usb.complete(self.db,usb,reply)
        clover_usb.complete(self.db,usb,reply)
        self.assertTrue(clover.validate(self.db,self.quote,self.user))
        self.assertIsNone(clover_usb.claim(self.db,usb))

    def test_sale_cannot_cross_merchants_environments_cashiers_or_registers(self):
        for changes in ({'merchant': 'OTHER'}, {'environment': 'production'}):
            with self.subTest(**changes), self.assertRaises(ValueError):
                clover.reserve(self.db, self.user, self.config._replace(**changes),
                               dict(self.quote, checkout_key='different-sale'), {})
        for changes in ({'id': 7}, {'location': 2}, {'register': 1}):
            other = SimpleNamespace(**{**vars(self.user), **changes})
            with self.subTest(**changes), self.assertRaises(ValueError):
                clover.reserve(self.db, other, self.config, self.quote, {})
        self.assertEqual(clover.pending(self.db, SimpleNamespace(id=7, location=1, register=3)),
                         {'other_cashier': True})
        self.assertEqual(self.db.execute('SELECT count(*) FROM clover_sales').fetchone()[0], 1)

    def test_configuration_rejects_unrelated_database_or_ambiguous_assignment(self):
        import json
        from unittest.mock import patch
        config = {'environment': 'sandbox', 'merchant_id': 'SHOP', 'database': 'practice.sqlite',
                  'registers': {'1/3': 'MINI'}, 'usb': {'MINI': {
                      'connector_id': '00000000-0000-4000-8000-000000000001', 'remote_app_id': 'test.app'}}}
        with patch.dict(clover.os.environ, POS_CLOVER_CONFIG='test.json'), \
                patch.object(clover.Path, 'read_text', side_effect=lambda: json.dumps(config)):
            self.assertIsNone(clover.terminal(1, 1, 'practice.sqlite'))
            with self.assertRaises(ValueError):
                clover.terminal(1, 3, 'other.sqlite')
            config['local_network'] = {'MINI': {'host': 'terminal.local', 'ca_file': 'test-ca'}}
            with self.assertRaises(ValueError):
                clover.terminal(1, 3, 'practice.sqlite')
            del config['local_network']
            config['usb']['MINI']['connector_id'] = 'invalid'
            with self.assertRaises(ValueError):
                clover.terminal(1, 3, 'practice.sqlite')
