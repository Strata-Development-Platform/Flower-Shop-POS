"""Explicit checkout tender choice and audited ticket payment-type corrections."""
from contextlib import closing
import json
import unittest

import test_locations
from app import financials


class OrderPaymentTypeTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner

    def create(self, **fields):
        return self.pos.post(self.owner, "/api/orders", {
            "payment_method": "cash", "items": [{"name": "Arrangement", "price": "10"}],
            "delivery_charge": "0", **fields})["entity_id"]

    def preview(self, eid, client=None):
        return self.pos.get(client or self.owner, f"/api/order/{eid}/payment-type")

    def correct(self, eid, method, *, client=None, status=200, **fields):
        return self.pos.post(client or self.owner, f"/api/order/{eid}/payment-type", {
            "method": method, "digest": self.preview(eid, client)["digest"], "reason": "Corrected tender from ticket", **fields}, status)

    def detail(self, eid):
        return self.pos.get(self.owner, f"/api/order/{eid}")

    def test_checkout_rejects_missing_placeholder_unknown_and_conflicting_types(self):
        body = {"items": [{"name": "Arrangement", "price": "10"}], "delivery_charge": 0}
        with closing(self.main.get_db()) as db:
            count = db.execute("SELECT count(*) FROM orders").fetchone()[0]
        for fields in ({}, {"payment_method": ""}, {"payment_method": "   "}, {"payment_method": "recorded"},
                       {"payment_method": "nonexistent"}, {"payment": {"amount": "10"}},
                       {"payment_method": "cash", "payment": {"method": "check", "amount": "10"}}):
            self.pos.post(self.owner, "/api/orders", {**body, **fields}, 400)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], count)
        self.assertEqual(self.pos.post(self.owner, "/api/orders/quote", body)["grand_total"], 10.7)

    def test_selected_type_is_saved_without_claiming_payment_received(self):
        for method in ("cash", "credit_card", "check"):
            eid = self.create(payment_method=method, payment_method_print="wrong label")
            detail = self.detail(eid)
            self.assertEqual(detail["payment_method"], method)
            self.assertNotEqual(detail["payment_method_print"], "wrong label")
            self.assertEqual(detail["payments"], [])
            self.assertEqual((detail["financial"]["paid"], detail["financial"]["due"]), (0, 10.7))
            self.assertIn(detail["payment_method_print"], self.owner.get(f"/print/{eid}/ticket?format=current").text)

    def test_correcting_existing_payment_preserves_money_and_updates_reports(self):
        cashier, _, _ = self.pos.add_staff("payment-cashier", [(1, "sales")])
        eid = self.create(payment={"method": "cash", "amount": "10.70"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET payment_method='recorded',payment_method_print=NULL WHERE entity_id=?", (eid,))
            db.execute("UPDATE payments SET method='recorded',raw='Original terminal evidence' WHERE entity_id=?", (eid,))
            original = dict(db.execute("SELECT * FROM payments WHERE entity_id=?", (eid,)).fetchone())
        before = self.detail(eid)
        self.correct(eid, "check", client=cashier)
        after = self.detail(eid)
        for field in ("grand_total", "tax", "cc_fee", "total_paid", "register_id", "created_at"):
            self.assertEqual(before[field], after[field])
        self.assertEqual(before["financial"], after["financial"])
        with closing(self.main.get_db()) as db:
            saved = dict(db.execute("SELECT * FROM payments WHERE entity_id=?", (eid,)).fetchone())
            self.assertEqual(saved, {**original, "method": "check"})
            audit = db.execute("SELECT actor,new FROM audit_log WHERE field='payment_type_correction' AND row_id=?", (str(eid),)).fetchone()
            self.assertIn("payment-cashier", audit["actor"])
            self.assertEqual(json.loads(audit["new"])["reason"], "Corrected tender from ticket")
        self.assertEqual(after["payment_method_print"], "Check")
        day = before["financial"]["business_date"]
        report = self.pos.get(self.owner, f"/api/reports/payment-types?period=custom&from={day}&to={day}")
        self.assertEqual(next(row["received"] for row in report["summary"] if row["code"] == "check"), 10.7)

    def test_unpaid_ticket_can_change_to_house_account_and_back_without_a_payment(self):
        eid = self.create(new_customer={"name": "Account buyer"})
        self.correct(eid, "house_account")
        billed = self.detail(eid)
        self.assertEqual(billed["payments"], [])
        self.assertEqual(billed["financial"]["due"], 10.7)
        self.assertTrue(billed["financial"]["house"])
        self.assertEqual(billed["house_account_due_date"], financials.net_30_due_date(billed["financial"]["business_date"]))
        self.correct(eid, "cash")
        cash = self.detail(eid)
        self.assertFalse(cash["financial"]["house"])
        self.assertIsNone(cash["house_account_due_date"])
        self.assertEqual((cash["financial"]["paid"], cash["financial"]["due"]), (0, 10.7))

    def test_correction_rechecks_changes_permissions_types_and_financial_activity(self):
        eid = self.create(payment={"method": "cash", "amount": "10.70"})
        old = self.preview(eid)
        self.correct(eid, "check")
        self.pos.post(self.owner, f"/api/order/{eid}/payment-type", {
            "digest": old["digest"], "method": "credit_card", "reason": "Old browser tab"}, 409)
        self.correct(eid, "cash", reason="", status=400)
        self.correct(eid, [], status=400)
        self.correct(eid, "recorded", status=400)
        self.correct(eid, "house_account", status=400)
        designer, _, _ = self.pos.add_staff("payment-designer", [(1, "designer")])
        self.pos.get(designer, f"/api/order/{eid}/payment-type", 403)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET selling_location_id=2 WHERE entity_id=?", (eid,))
        self.pos.get(self.owner, f"/api/order/{eid}/payment-type", 403)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET selling_location_id=1 WHERE entity_id=?", (eid,))
        payment = self.detail(eid)["checkout_refundable"][0]
        self.pos.post(self.owner, f"/api/order/{eid}/refund", {
            "request_key": "payment-type-refund-fixture", "payment_id": payment["id"], "cents": 100, "reason": "Returned"})
        self.assertIn("refund", self.preview(eid)["blocked"])
        self.correct(eid, "cash", status=409)

    def test_custom_types_inactive_choices_and_provider_or_imported_tickets(self):
        rows = self.pos.post(self.owner, "/api/settings/payment-types", {"name": "Shop terminal"})["rows"]
        code = next(row["code"] for row in rows if row["name"] == "Shop terminal")
        eid = self.create(payment_method=code)
        self.assertEqual(self.detail(eid)["payment_method_print"], "Shop terminal")
        self.owner.put(f"/api/settings/payment-types/{code}", json={"active": False})
        self.pos.post(self.owner, "/api/orders", {"payment_method": code,
            "items": [{"name": "Arrangement", "price": "10"}]}, 400)
        self.correct(eid, code, status=400)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET payment_method='fsn-provider' WHERE entity_id=?", (eid,))
        self.correct(eid, "cash", status=409)
        self.assertIn("Imported", self.preview(1)["blocked"])

    def test_draft_requires_payment_choice_before_publishing(self):
        eid = self.create()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET is_draft=1,payment_method=NULL,payment_method_print=NULL WHERE entity_id=?", (eid,))
        self.pos.post(self.owner, f"/api/order/{eid}/draft", {"is_draft": False}, 400)
        self.assertTrue(self.detail(eid)["is_draft"])
        self.correct(eid, "check")
        self.pos.post(self.owner, f"/api/order/{eid}/draft", {"is_draft": False})
        self.assertFalse(self.detail(eid)["is_draft"])

    def test_split_payments_cannot_be_reclassified_as_one_tender(self):
        eid = self.create(payment={"method": "cash", "amount": "5"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO payments(entity_id,method,amount,source,collection_location_id,register_id) VALUES (?,'check',5.7,'clone',1,1)", (eid,))
            db.execute("UPDATE orders SET total_paid=10.7 WHERE entity_id=?", (eid,))
            before = [tuple(row) for row in db.execute("SELECT * FROM payments WHERE entity_id=?", (eid,))]
        self.correct(eid, "cash", status=409)
        with closing(self.main.get_db()) as db:
            self.assertEqual([tuple(row) for row in db.execute("SELECT * FROM payments WHERE entity_id=?", (eid,))], before)

    def test_legacy_house_reference_preserves_existing_billing(self):
        eid = self.create(new_customer={"name": "Legacy account buyer"}, channel_suffix="HA")
        self.assertTrue(self.detail(eid)["financial"]["house"])
        self.assertIn("Accounting review", self.preview(eid)["blocked"])
        self.correct(eid, "check", status=409)
        self.assertTrue(self.detail(eid)["financial"]["house"])
