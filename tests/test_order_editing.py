"""Order edits reprice unpaid accounts and keep recorded-tender amounts immutable."""
from contextlib import closing
from copy import deepcopy
import unittest

import test_locations
from app import receivables


class OrderEditingTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.pos.post(self.owner, "/api/staff/register", {"register_id": 1})

    def order(self, **extra):
        return self.pos.post(self.owner, "/api/orders", {"payment_method": "cash", "delivery_charge": 0,
            "items": [{"name": "Roses", "qty": 2, "price": "10"}], **extra})["entity_id"]

    def view(self, eid):
        return self.pos.get(self.owner, f"/api/order/{eid}/edit")

    def body(self, view):
        return {"digest": view["digest"], "reason": "Customer requested correction", "items": deepcopy(view["items"]),
                "charges": deepcopy(view["charges"])}

    def save(self, eid, body, status=200):
        return self.pos.post(self.owner, f"/api/order/{eid}/edit", body, status)

    def test_repricing_updates_invoice_customer_house_balance_statement_and_live_ticket(self):
        eid = self.order(payment_method="house_account", charge_to_house_account=True, new_customer={"name": "House Buyer"})
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        cid = detail["customer_id"]
        self.assertEqual(detail["financial"]["due"], 21.4)
        body = self.body(self.view(eid))
        body["items"][0].update(name="Premium roses", qty=3, price="15")
        body["charges"].update(delivery_charge="5", tax_delivery=True)
        quote = self.pos.post(self.owner, f"/api/order/{eid}/edit/quote", body)
        self.assertEqual((quote["tax"], quote["grand_total"]), (3.5, 53.5))
        self.save(eid, body)
        after = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual((after["tax"], after["grand_total"], after["financial"]["due"]), (3.5, 53.5, 53.5))
        account = self.pos.get(self.owner, f"/api/customer-account?key=customer:{cid}")
        self.assertEqual(account["house_account"]["open_balance"], 53.5)
        self.assertEqual(account["known_due"], 53.5)
        statement = self.owner.get(f"/print/accounts/customer:{cid}/receivables")
        self.assertEqual(statement.status_code, 200)
        self.assertIn("$53.50", statement.text)
        self.assertIn("Premium roses", statement.text)
        self.assertEqual(self.pos.get(self.owner, "/api/reports/accounts-receivable")["open_balance"], 53.5)
        ticket = self.owner.get(f"/print/{eid}/ticket").text
        self.assertIn("Premium roses", ticket)
        self.assertIn("$53.50", ticket)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (eid,)).fetchone()[0], 0)

    def test_add_remove_reprices_without_leaving_void_review_or_stale_verified_balance(self):
        eid = self.order(payment_method="house_account", charge_to_house_account=True, new_customer={"name": "House Buyer"})
        with closing(self.main.get_rw()) as db, db:
            receivables.save_review(db, eid, 2140, "old evidence", "Prior balance", "2026-11-19")
        body = self.body(self.view(eid))
        body["items"] = [{"line_no": None, "name": "Replacement lilies", "variant": "White", "category": "Flowers", "sku": "LILY", "qty": 1, "price": "30", "discount": 0}]
        self.save(eid, body)
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual(detail["financial"]["kind"], "Invoice")
        self.assertEqual(detail["financial"]["due"], 32.1)
        self.assertEqual([item["name"] for item in detail["items"]], ["Replacement lilies"])
        with closing(self.main.get_db()) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM receivable_reviews WHERE entity_id=?", (eid,)).fetchone())
            self.assertGreaterEqual(db.execute("SELECT count(*) FROM order_versions WHERE entity_id=?", (eid,)).fetchone()[0], 3)

    def test_tender_paid_and_partially_paid_orders_allow_descriptions_but_no_financial_mutation(self):
        for amount in ("21.40", "5"):
            eid = self.order(payment={"method": "cash", "amount": amount})
            view = self.view(eid)
            self.assertTrue(view["pricing_locked"])
            with closing(self.main.get_db()) as db:
                before = dict(db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone())
                payments = [tuple(row) for row in db.execute("SELECT * FROM payments WHERE entity_id=?", (eid,))]
            item = {key: value for key, value in view["items"][0].items() if key not in ("price", "qty", "discount")}
            item.update(name="Roses for special occasion", variant="Red and white", category="Sympathy")
            payload = {"digest": view["digest"], "reason": "Correct description only", "items": [item]}
            self.save(eid, payload)
            with closing(self.main.get_db()) as db:
                after = dict(db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone())
                self.assertEqual(payments, [tuple(row) for row in db.execute("SELECT * FROM payments WHERE entity_id=?", (eid,))])
            for key in ("subtotal", "tax", "grand_total", "base_grand_total", "total_paid", "delivery_charge", "wire_out_fee", "tips", "payment_method"):
                self.assertEqual(before[key], after[key], key)
            current = self.view(eid)
            for mutation in ({"price": 1}, {"qty": 20}, {"discount": 2}):
                self.save(eid, {"digest": current["digest"], "reason": "Attempt price change", "items": [{**item, **mutation}]}, 409)
            self.save(eid, {"digest": current["digest"], "reason": "Attempt fee change", "items": [item], "charges": {}}, 409)
            self.pos.post(self.owner, f"/api/order/{eid}/void_item", {"line_no": item["line_no"]}, 409)

    def test_house_account_collection_allows_repricing_but_stale_edit_cannot_overwrite_payment(self):
        eid = self.order(payment_method="house_account", charge_to_house_account=True, new_customer={"name": "House Buyer"})
        old = self.body(self.view(eid))
        self.pos.post(self.owner, f"/api/collections/{eid}", {"method": "cash", "amount": "5", "request_key": "edit-house-collection-key"})
        old["items"][0]["price"] = "100"
        self.save(eid, old, 409)
        self.assertIsNone(self.view(eid)["pricing_locked"])
        current = self.body(self.view(eid))
        current["items"][0].update(name="Replacement lilies", price="15", product_id="LILY-NEW", sku="LILY", qty=1)
        self.save(eid, current)
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        cid = detail["customer_id"]
        self.assertEqual(detail["items"][0]["product_id"], "LILY-NEW")
        self.assertEqual(self.pos.get(self.owner, f"/api/customer-account?key=customer:{cid}")["house_account"]["open_balance"], 11.05)
        lower = self.body(self.view(eid))
        lower["items"][0].update(price="1", qty=1)
        self.save(eid, lower)
        self.assertEqual(self.pos.get(self.owner, f"/api/customer-account?key=customer:{cid}")["house_account"]["open_balance"], -3.93)
        statement = self.owner.get(f"/print/accounts/customer:{cid}/receivables")
        self.assertIn("-$3.93", statement.text)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT sum(cents) FROM invoice_collections WHERE entity_id=?", (eid,)).fetchone()[0], 500)
        zero = self.body(self.view(eid))
        zero["items"][0]["price"] = "0"
        self.save(eid, zero)
        self.assertEqual(self.pos.get(self.owner, f"/api/customer-account?key=customer:{cid}")["house_account"]["open_balance"], -5)
        raised = self.body(self.view(eid))
        raised["items"][0]["price"] = "20"
        self.save(eid, raised)
        self.assertEqual(self.pos.get(self.owner, f"/api/customer-account?key=customer:{cid}")["house_account"]["open_balance"], 16.4)

    def test_invalid_edit_is_atomic_and_roles_cannot_edit_other_locations(self):
        eid = self.order()
        original = self.body(self.view(eid))
        for value in (-1, "NaN", "Infinity"):
            body = deepcopy(original)
            body["items"][0]["price"] = value
            self.save(eid, body, 400)
        self.assertEqual(self.view(eid)["digest"], original["digest"])
        cashier, _, _ = self.pos.add_staff("edit-cashier", [(1, "sales")])
        self.pos.get(cashier, f"/api/order/{eid}/edit", 403)
        self.pos.post(cashier, f"/api/order/{eid}/edit", original, 403)
        manager, _, _ = self.pos.add_staff("edit-manager", [(self.pos.branch, "manager")])
        self.pos.get(manager, f"/api/order/{eid}/edit", 403)

    def test_paid_card_text_edits_preserve_whitespace_and_require_fresh_ticket_print(self):
        eid = self.order(payment={"method": "cash", "amount": "21.40"})
        self.pos.post(self.owner, f"/api/order/{eid}/ticket-printed", {"printed": True})
        text = "\n  With love\n\nFrom all of us\n"
        self.pos.post(self.owner, f"/api/order/{eid}/correct", {"field": "card_message", "value": text})
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertFalse(detail["ticket_is_printed"])
        self.assertEqual(detail["card_message"], text)
        self.assertEqual(detail["total_paid"], 21.4)
        self.assertEqual(detail["grand_total"], 21.4)
        self.pos.post(self.owner, f"/api/order/{eid}/correct", {"field": "recipient_text", "value": "Corrected Recipient\n14 Recipient Road"})
        listed = self.pos.get(self.owner, "/api/orders")["rows"]
        self.assertEqual(next(row for row in listed if row["entity_id"] == eid)["recipient_name"], "Corrected Recipient")

    def test_imported_order_can_edit_descriptions_without_rewriting_archived_financials(self):
        eid = self.order(payment={"method": "cash", "amount": "21.40"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET source='archive' WHERE entity_id=?", (eid,))
            db.execute("UPDATE order_items SET source='archive' WHERE entity_id=?", (eid,))
            db.execute("UPDATE payments SET source='archive' WHERE entity_id=?", (eid,))
        view = self.view(eid)
        self.assertIn("Imported", view["pricing_locked"])
        item = {key: value for key, value in view["items"][0].items() if key not in ("price", "qty", "discount")}
        item["name"] = "Corrected archived description"
        self.save(eid, {"digest": view["digest"], "reason": "Correct spelling", "items": [item]})
        self.assertEqual(self.pos.get(self.owner, f"/api/order/{eid}")["items"][0]["name"], item["name"])

    def test_imported_verified_house_ticket_can_replace_products_and_change_balance(self):
        eid = self.order(payment_method="house_account", charge_to_house_account=True, new_customer={"name": "Imported House Buyer"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET source='archive',report_tax_rate='Default - 7%' WHERE entity_id=?", (eid,))
            db.execute("UPDATE order_items SET source='archive' WHERE entity_id=?", (eid,))
            report = receivables.Receivables(db, self.main.financials.OrderLedger(db, entity_id=eid))
            receivables.save_review(db, eid, 2140, report.invoice(eid)["evidence"], "Verified original statement", "2026-11-19")
        self.pos.post(self.owner, f"/api/collections/{eid}", {"method": "cash", "amount": "5", "request_key": "imported-house-edit-collection"})
        view = self.view(eid)
        self.assertIsNone(view["pricing_locked"])
        body = self.body(view)
        body["items"] = [{"line_no": None, "name": "New arrangement", "product_id": "NEW", "sku": "NEW", "qty": 1, "price": "30", "discount": 0}]
        self.save(eid, body)
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual(detail["source"], "archive")
        self.assertEqual(detail["grand_total"], 32.1)
        cid = detail["customer_id"]
        account = self.pos.get(self.owner, f"/api/customer-account?key=customer:{cid}")
        self.assertEqual(account["house_account"]["open_balance"], 27.1)
        self.assertIn("New arrangement", self.owner.get(f"/print/accounts/customer:{cid}/receivables").text)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT sum(cents) FROM invoice_collections WHERE entity_id=?", (eid,)).fetchone()[0], 500)
            self.assertIsNotNone(db.execute("SELECT 1 FROM order_versions WHERE entity_id=? AND kind='before_order_edit'", (eid,)).fetchone())

    def test_house_credit_reduces_net_balance_without_negative_collection_allocations(self):
        first = self.order(payment_method="house_account", charge_to_house_account=True, new_customer={"name": "Credit Buyer"})
        cid = self.pos.get(self.owner, f"/api/order/{first}")["customer_id"]
        self.pos.post(self.owner, f"/api/collections/{first}", {"method": "cash", "amount": "21.40", "request_key": "house-fully-paid-before-edit"})
        second = self.order(payment_method="house_account", charge_to_house_account=True, customer_id=cid)
        body = self.body(self.view(first))
        body["items"][0].update(qty=1, price="10")
        self.save(first, body)
        account = self.pos.get(self.owner, f"/api/collections/accounts/{cid}")
        self.assertEqual(account["open_balance"], 10.7)
        self.assertEqual(sorted(row["open_balance"] for row in account["rows"]), [-10.7, 21.4])
        quote = self.pos.post(self.owner, f"/api/collections/accounts/{cid}/quote", {"method": "cash", "amount": "10.70"})
        self.assertEqual([(row["entity_id"], row["cents"]) for row in quote["allocations"]], [(second, 1070)])

    def test_house_ticket_with_received_tender_can_reduce_to_credit_without_false_payment_flag(self):
        eid = self.order(payment_method="house_account", charge_to_house_account=True,
                         new_customer={"name": "Tender House Buyer"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET total_paid=21.4 WHERE entity_id=?", (eid,))
            db.execute("INSERT INTO payments(entity_id,method,amount,source) VALUES(?,'cash',21.4,'clone')", (eid,))
        body = self.body(self.view(eid))
        body["items"][0].update(price="1", qty=1)
        self.save(eid, body)
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual(detail["total_paid"], 21.4)
        self.assertEqual(detail["grand_total"], 1.07)
        self.assertNotIn("Recorded payment exceeds invoice total", detail["financial"]["flags"])
        self.assertEqual(self.pos.get(self.owner, f"/api/customer-account?key=customer:{detail['customer_id']}")["house_account"]["open_balance"], -20.33)
