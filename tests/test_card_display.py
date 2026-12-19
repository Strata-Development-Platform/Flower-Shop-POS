"""Synthetic processor data only. No live customers or network."""
from contextlib import closing
import sqlite3
import unittest
from unittest.mock import Mock

from app import card_display as cards, cardpointe_execution, gateway_attempts as attempts
from test_cardpointe_pos_checkout import PosCheckoutFixture


class CardDisplayTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        attempts.initialize(self.db)
        self.db.executescript("""
            CREATE TABLE payments(id INTEGER PRIMARY KEY, entity_id INTEGER, amount REAL);
            CREATE TABLE invoice_collections(id INTEGER PRIMARY KEY, payment_id INTEGER, entity_id INTEGER, account_request_key TEXT);
            INSERT INTO payments VALUES(1,10,3),(2,10,4),(3,11,6),(4,10,2);
            INSERT INTO invoice_collections VALUES(20,2,10,'batch'),(21,3,11,'batch');
        """)

    def prepare(self, key):
        return attempts.prepare(self.db, checkout_key=key, provider="cardpointe",
                                merchant="123", environment="uat", amount_cents=1000,
                                actor="seller", context_hash="a"*64)["id"]

    def test_only_allowlisted_fields_and_valid_dates(self):
        self.assertEqual(cards.cardpointe({"account": "XXXXXXXXXXXX0004", "expiry": "0531"}), ("0004", "0531", None))
        self.assertEqual(cards.cardpointe({"token": "9"*12+"1000", "expiry": "0031"}), ("1000", None, None))
        self.assertIsNone(cards.cardpointe({"account": "4"*16, "expiry": "0131", "cvv": "123"}))
        self.assertIsNone(cards.cardpointe({"cardNumber": "9"*16}))
        self.assertIsNone(cards.cardpointe({"account": "****1234"}, token="9"*16))
        self.assertEqual(cards.cardpointe({"account": "****1234", "expiry": "0131"}, expiry="0231"), ("1234", None, None))
        self.assertIsNone(cards.cardpointe({"account": ["1111"], "expiry": {}}))
        self.assertEqual(cards.label("1111 expires 01/2030"), "")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO gateway_card_display(attempt_id,last_four,expiry) VALUES('bad','12345','0131')")

    def test_card_brand_needs_unambiguous_supported_evidence(self):
        self.assertEqual(cards.cardpointe({"account": "****0091", "accttype": "MC"})[2], "MasterCard")
        self.assertIsNone(cards.cardpointe({"account": "****0091", "cardtype": "Visa"}, {"accttype": "MC"})[2])
        self.assertIsNone(cards.brand("1234567890123456"))
        self.assertIsNone(cards.brand("<script>"))

    def test_upgrade_does_not_invent_a_card_type(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""
                CREATE TABLE gateway_card_display(attempt_id TEXT PRIMARY KEY,last_four TEXT,expiry TEXT);
                INSERT INTO gateway_card_display VALUES('existing','0004','0129');
                CREATE TABLE clover_card_display(external_id TEXT PRIMARY KEY,last_four TEXT);
            """)
            cards.initialize(db)
            cards.initialize(db)
            self.assertEqual(db.execute("SELECT last_four,expiry,brand FROM gateway_card_display").fetchone(),
                             ("0004", "0129", None))
            self.assertIn("brand", {r[1] for r in db.execute("PRAGMA table_info(clover_card_display)")})

    def test_stripe_requires_linked_charge_and_card_fields(self):
        charge = {"payment_intent": "pi_test", "payment_method_details": {"type": "card", "card": {
            "brand": "mastercard", "last4": "0222", "exp_month": 1, "exp_year": 2033}}}
        self.assertEqual(cards.stripe({"id": "pi_test", "latest_charge": charge}), ("0222", "0133", "MasterCard"))
        self.assertIsNone(cards.stripe({"id": "pi_other", "latest_charge": charge}))
        self.assertIsNone(cards.stripe({"id": "pi_test", "latest_charge": "ch_test"}))

    def test_payment_scope_split_account_and_decline(self):
        for ref, ledger, last in [("111", "payments:1", "0001"), ("222", "account:batch", "0002"),
                                  ("333", None, "0003")]:
            aid = self.prepare(ref)
            attempts.claim(self.db, aid)
            attempts.record(self.db, aid, status="approved" if ledger else "declined",
                            retrieval_ref=ref, card=(last, "0129"))
            if ledger:
                attempts.post(self.db, aid, ledger_writer=lambda *_: ledger)
            else:
                self.assertEqual(cards.attempt_label(self.db, aid), "")
        self.assertEqual(cards.payment_labels(self.db, 10), {1: "Card ending 0001", 2: "Card ending 0002"})
        self.assertEqual(cards.payment_labels(self.db, 11), {3: "Card ending 0002"})
        self.assertEqual(cards.event_label(self.db, "order:10:1"), "Card ending 0001")
        self.assertEqual(cards.event_label(self.db, "order:10:4"), "")
        self.assertEqual(cards.event_label(self.db, "order:11:1"), "")
        self.assertEqual(cards.event_label(self.db, "collection:20"), "Card ending 0002")
        self.assertEqual(cards.event_label(self.db, "collection:21"), "Card ending 0002")
        self.assertEqual(cards.event_label(self.db, "proposal:10:1"), "")

        self.assertEqual(cards.matching_order_ids(self.db, "0001"), {10})
        self.assertEqual(cards.matching_order_ids(self.db, "0002"), {10, 11})
        self.assertEqual(cards.matching_order_ids(self.db, "0003"), set())
        self.db.execute("UPDATE payments SET amount=-6 WHERE id=3")
        self.assertEqual(cards.matching_order_ids(self.db, "0002"), {10})

    def test_clover_only_matches_linked_payments(self):
        self.db.execute("INSERT INTO clover_card_display(external_id,last_four,actor) VALUES('sale','0007',1)")
        self.assertEqual(cards.matching_order_ids(self.db, "0007"), set())
        self.db.execute("UPDATE clover_card_display SET payment_id=1")
        self.assertEqual(cards.matching_order_ids(self.db, "0007"), {10})
        for value in ("007", "00007", "%007", "０００７", "7", None):
            self.assertEqual(cards.matching_order_ids(self.db, value), set())

    def test_terminal_and_recovered_authorizations(self):
        for terminal in (True, False):
            aid = self.prepare(str(terminal))
            gateway = Mock(merchant_id="123")
            ref = "123456789012" if terminal else "123456789013"
            gateway.inquire.return_value = {"merchid": "123", "retref": ref, "orderid": aid,
                "respstat": "A", "setlstat": "Accepted", "amount": "10.00",
                "account": "************0042", "expiry": "0629"}
            if terminal:
                device = Mock(merchant_id="123", environment="uat")
                device.authorize.return_value = {"retref": ref, "merchid": "123"}
                result = cardpointe_execution.execute_terminal(self.db, gateway, device, "hsn", aid)
            else:
                attempts.claim(self.db, aid)
                attempts.record(self.db, aid, status="uncertain", retrieval_ref=ref)
                result = cardpointe_execution.reconcile(self.db, gateway, aid, environment="uat")
            self.assertEqual(result["status"], "approved")
            self.assertNotIn("expiry", result)
            self.assertEqual(cards.attempt_label(self.db, aid), "Card ending 0042")
            self.assertEqual(cards.matching_order_ids(self.db, "0042"), set())


class ReceiptTests(PosCheckoutFixture):
    token = "9000000000000012"

    def test_search_by_posted_card_only_exposes_match(self):
        self.activate()
        eid = self.submit(self.order()).json()["entity_id"]
        for endpoint, key in (("/api/search", "orders"), ("/api/orders", "rows")):
            for query in ("0012", "card:0012"):
                response = self.owner.get(endpoint, params={"q": query})
                rows = response.json()[key]
                self.assertEqual([r["entity_id"] for r in rows if r.get("card_match")], [eid])
                for value in (self.token, "12/2030", "last_four", "expiry"):
                    self.assertNotIn(value, response.text)
        self.gateway.authorize.assert_called_once()

    def test_approved_sale_reprint_and_admin_only_audit(self):
        self.activate()
        self.fixture.enable_payment_receipts()
        body = self.order(customer_email="buyer@example.test")
        original = self.gateway.authorize.side_effect
        self.gateway.authorize.side_effect = lambda **kw: {**original(**kw), "cardtype": "MC"}
        first = self.submit(body)
        self.assertEqual(first.status_code, 200, first.text)
        eid = first.json()["entity_id"]
        self.assertEqual(first.json(), self.submit(body, token=False).json())
        self.gateway.authorize.assert_called_once()
        label = "Card ending 0012"
        queued = self.fixture.queued_receipts()
        self.assertEqual(len(queued), 1)
        mail = queued[0].get_body(("plain",)).get_content()
        self.assertIn(label, mail)
        self.assertNotIn("12/2030", mail)
        for view in ("receipt", "invoice", "ticket", "workorder"):
            page = self.owner.get(f"/print/{eid}/{view}")
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.text.count(label), 0 if view == "workorder" else 1, view)
            self.assertNotIn(self.token, page.text)
            self.assertNotIn("12/2030", page.text)
        order = self.owner.get(f"/api/order/{eid}")
        self.assertIn(label, order.json()["payments"][0]["method_label"])
        self.assertNotIn("12/2030", order.text)
        settings = {"receipt_mode": "network", "receipt_address": "192.168.1.20"}
        printer = self.main.receipt_printing
        thermal = printer.format_receipt(printer.configuration(settings), settings, order.json())
        self.assertIn(label.encode(), thermal)
        self.assertNotIn(b"12/2030", thermal)
        url = f"/api/order/{eid}/audit"
        audit = self.owner.get(url)
        self.assertEqual(audit.json()["audit"][0]["new"], label + " expires 12/2030")
        self.assertIn("no-store", audit.headers["cache-control"])
        self.assertEqual(audit.json()["audit"][0]["card"],
                         {"type": "MasterCard", "number": "xxxx-xxxx-xxxx-0012",
                          "expiration": "12/2030", "source": "POS"})
        self.assertNotIn("xxxx-xxxx", order.text)
        self.assertNotIn("xxxx-xxxx", mail)
        seller, _, _ = self.fixture.add_staff("card-audit-sales", [(1, "sales")])
        self.assertEqual(seller.get(url).status_code, 403)
        manager, _, _ = self.fixture.add_staff("card-audit-manager", [(1, "manager")])
        public = manager.get(url)
        self.assertEqual(public.status_code, 200)
        self.assertIn(label, public.text)
        self.assertNotIn("12/2030", public.text)
        self.assertNotIn("card", public.json()["audit"][0])
        with closing(self.main.get_db()) as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT last_four,expiry FROM gateway_card_display")],
                             [("0012", "1230")])
            self.assertFalse(db.execute("SELECT 1 FROM audit_log WHERE new LIKE '%expires 12/2030%'").fetchone())
