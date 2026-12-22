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

    def test_checkout_discount_amount_and_percent_reduce_merchandise_before_tax(self):
        self.pos.post(self.owner, "/api/settings", {"tax_rate": "7", "tax_delivery": "1"})
        base = {"payment_method": "cash", "items": [
            {"name": "Arrangement", "price": "30"}, {"name": "Vase", "price": "20"}],
            "delivery_charge": "5"}
        for spec in ({"mode": "amount", "value": "10"}, {"mode": "percent", "value": "20"}):
            body = {**base, "sale_discount": spec}
            quote = self.pos.post(self.owner, "/api/orders/quote", body)
            self.assertEqual((quote["discount"], quote["tax"], quote["grand_total"]), (10, 3.15, 48.15))
            result = self.pos.post(self.owner, "/api/orders", {**body, "expected_total": quote["grand_total"]})
            eid = result["entity_id"]
            with closing(self.main.get_db()) as db:
                lines = db.execute("SELECT discount,tax FROM order_items WHERE entity_id=? ORDER BY line_no", (eid,)).fetchall()
                self.assertEqual([tuple(row) for row in lines], [(6, 1.68), (4, 1.12)])
        for spec in ({"mode": "percent", "value": "101"}, {"mode": "amount", "value": "51"},
                     {"mode": "percent", "value": "-1"}):
            self.pos.post(self.owner, "/api/orders/quote", {**base, "sale_discount": spec}, 400)
        cashier, _, _ = self.pos.add_staff("discount-cashier", [(1, "sales")])
        self.pos.post(cashier, "/api/orders", {**base, "sale_discount": {"mode": "percent", "value": "5"}}, 403)

    def test_customer_tax_exemption_requires_id_and_preserves_saved_order_tax(self):
        eid = self.create(new_customer={"name": "Exemption fixture"})
        cid = self.detail(eid)["customer_id"]
        url = f"/api/customer/{cid}/profile"
        profile = self.pos.get(self.owner, url)
        self.assertFalse(profile["tax_exempt"])
        self.pos.post(self.owner, url, {"expected_revision": profile["record_revision"],
            "fields": {"tax_exempt": True, "tax_exempt_id": " "}}, 400)
        saved = self.pos.post(self.owner, url, {"expected_revision": profile["record_revision"],
            "fields": {"tax_exempt": True, "tax_exempt_id": "EX-00017"}})["profile"]
        self.assertTrue(saved["tax_exempt"])
        self.assertEqual(saved["tax_exempt_id"], "EX-00017")
        body = {"items": [{"name": "Flowers", "price": "10"}], "payment_method": "cash",
                "delivery_charge": "0", "customer_id": cid}
        quote = self.pos.post(self.owner, "/api/orders/quote", body)
        self.assertTrue(quote["tax_exempt"])
        self.assertEqual((quote["tax"], quote["grand_total"]), (0, 10))
        new_eid = self.pos.post(self.owner, "/api/orders", {**body, "expected_total": 10})["entity_id"]
        with closing(self.main.get_db()) as db:
            self.assertEqual(tuple(db.execute("SELECT tax,tax_exempt_id FROM orders WHERE entity_id=?", (new_eid,)).fetchone()), (0, "EX-00017"))
            self.assertEqual(db.execute("SELECT tax FROM orders WHERE entity_id=?", (eid,)).fetchone()[0], 0.7)
        self.pos.post(self.owner, url, {"expected_revision": saved["record_revision"],
            "fields": {"tax_exempt_id": ""}}, 400)
        self.pos.post(self.owner, url, {"expected_revision": saved["record_revision"],
            "fields": {"tax_exempt": False}})
        taxable = self.pos.post(self.owner, "/api/orders/quote", {**body, "tax_exempt": True, "tax_exempt_id": "FORGED"})
        self.assertFalse(taxable["tax_exempt"])
        self.assertEqual(taxable["tax"], 0.7)
        with closing(self.main.get_db()) as db:
            self.assertEqual(tuple(db.execute("SELECT tax,tax_exempt_id FROM orders WHERE entity_id=?", (new_eid,)).fetchone()), (0, "EX-00017"))

    def test_order_tax_exemption_is_scoped_to_this_pos_sale(self):
        self.pos.post(self.owner, "/api/settings", {"tax_rate": "7", "tax_delivery": "1"})
        body = {"items": [{"name": "Flowers", "price": "10"}], "payment_method": "cash",
                "delivery_charge": "5", "order_tax_exemption": "  EX-007  "}
        quote = self.pos.post(self.owner, "/api/orders/quote", body)
        self.assertEqual((quote["tax_exempt_id"], quote["tax"], quote["grand_total"]), ("EX-007", 0, 15))
        eid = self.pos.post(self.owner, "/api/orders", {**body, "expected_total": 15})["entity_id"]
        detail = self.detail(eid)
        self.assertEqual((detail["tax_exempt_id"], detail["tax"], detail["items"][0]["tax"]), ("EX-007", 0, 0))
        for value in (" ", "A" * 255, "A\nB", False):
            invalid = {**body, "order_tax_exemption": value}
            self.pos.post(self.owner, "/api/orders/quote", invalid, 400)
            self.pos.post(self.owner, "/api/orders", invalid, 400)
        taxable = self.pos.post(self.owner, "/api/orders/quote", {**body, "order_tax_exemption": None})
        self.assertEqual((taxable["tax_exempt_id"], taxable["tax"]), (None, 1.05))
        with closing(self.main.get_db()) as db, self.assertRaisesRegex(ValueError, "only at the POS"):
            self.main.checkout_price(body, {}, db)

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

    def test_legacy_cash_and_check_labels_without_payment_fields_do_not_claim_receipt(self):
        for method in ("cash", "check"):
            eid = self.create(payment_method=method, payment_method_print="wrong label")
            detail = self.detail(eid)
            self.assertEqual(detail["payment_method"], method)
            self.assertNotEqual(detail["payment_method_print"], "wrong label")
            self.assertEqual(detail["payments"], [])
            self.assertEqual((detail["financial"]["paid"], detail["financial"]["due"]), (0, 10.7))
            self.assertIn(detail["payment_method_print"], self.owner.get(f"/print/{eid}/ticket?format=current").text)

    def test_all_checkout_tenders_require_a_positive_amount_at_completion_only(self):
        rows = self.pos.post(self.owner, "/api/settings/payment-types", {"name": "Gift voucher"})["rows"]
        voucher = next(row["code"] for row in rows if row["custom"])
        with closing(self.main.get_db()) as db:
            before = db.execute("SELECT count(*) FROM orders").fetchone()[0]
        for method in (voucher, "credit_card", "cash", "check"):
            body = {"payment_method": method, "items": [{"name": "Flowers", "price": "10"}],
                    "delivery_charge": 0, "external_card_confirmed": method == "credit_card"}
            quote = self.pos.post(self.owner, "/api/orders/quote", body)
            self.assertEqual((quote["before_credit_fee"], quote["payment_total"]), (10.70, None))
            self.pos.post(self.owner, "/api/orders", {**body, "amount_paid": None}, 400)
            for payment in (None, {"method": method}, {"method": method, "amount": ""},
                            {"method": method, "amount": "0.00"}, {"method": method, "amount": 0}):
                with self.subTest(method=method, payment=payment):
                    result = self.pos.post(self.owner, "/api/orders", {**body, "payment": payment}, 400)
                    self.assertIn("greater than zero", result["error"])
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], before)

    def test_review_old_unrecorded_payments_and_record_verified_receipts_once(self):
        rows = self.pos.post(self.owner, "/api/settings/payment-types", {"name": "Gift voucher"})["rows"]
        voucher = next(row["code"] for row in rows if row["custom"])
        first, second, cancelled, draft, other_store = [self.create() for _ in range(5)]
        cash = self.create(payment_method="cash")
        check = self.create(payment_method="check")
        self.create(payment_method="cash", payment={"method":"cash", "amount":"3.50"})
        self.create(payment_method="check", payment={"method":"check", "amount":"10.70"})
        self.create(payment_method=voucher, payment={"method": voucher, "amount": "4"})
        self.create(payment_method="credit_card", payment={"method": "credit_card", "amount": "10.70"})
        with closing(self.main.get_rw()) as db, db:
            # Recreate ticket headers saved by the old checkout with no receipt rows.
            for eid in (first, second, cancelled, draft, other_store):
                db.execute("UPDATE orders SET payment_method=? WHERE entity_id=?",
                           (voucher if eid == first else "credit_card", eid))
            db.execute("UPDATE orders SET status='Cancelled' WHERE entity_id=?", (cancelled,))
            db.execute("UPDATE orders SET is_draft=1 WHERE entity_id=?", (draft,))
            db.execute("UPDATE orders SET selling_location_id=2 WHERE entity_id=?", (other_store,))
        url = "/api/orders?payment_review=missing"
        report = self.pos.get(self.owner, url)
        self.assertEqual({r["entity_id"] for r in report["rows"]}, {first, second, cash, check})
        for eid, method in ((first, voucher), (second, "credit_card"), (cash, "cash"), (check, "check")):
            self.assertEqual(self.detail(eid)["payments"], [])
            preview = self.preview(eid)
            self.assertTrue(preview["can_mark_paid"])
            body = {"method": method, "reason": "Matched original receipt", "digest": preview["digest"],
                    "mark_paid": True, "external_card_confirmed": method == "credit_card"}
            self.pos.post(self.owner, f"/api/order/{eid}/payment-type", body)
            self.pos.post(self.owner, f"/api/order/{eid}/payment-type", body, 409)
            saved = self.detail(eid)
            self.assertEqual(saved["financial"]["due"], 0)
            self.assertEqual([(r["method"], r["amount"]) for r in saved["payments"]], [(method, 10.70)])
        self.assertEqual(self.pos.get(self.owner, url)["total"], 0)

    def test_custom_and_offline_receipts_reduce_only_the_remaining_balance(self):
        types = self.pos.post(self.owner, "/api/settings/payment-types", {"name": "Gift voucher"})
        voucher = next(row["code"] for row in types["rows"] if row["custom"])
        self.pos.post(self.owner, "/api/location/settings", {
            "credit_card_fee_enabled": "1", "credit_card_fee_rate": "3", "tax_credit_card_fee": "1"})
        for index, (method, amount, paid, due) in enumerate([
            (voucher, "10.70", 10.70, 0), ("credit_card", "10.70", 11.04, 0),
            (voucher, "4.00", 4, 6.70), ("credit_card", "4.00", 4.13, 6.70),
        ]):
            with self.subTest(method=method, amount=amount):
                body = {"payment_method": method, "payment": {"method": method, "amount": amount},
                        "items": [{"name": "Flowers", "price": "10"}], "delivery_charge": "0"}
                if method == "credit_card":
                    body["external_card_confirmed"] = True
                quote = self.pos.post(self.owner, "/api/orders/quote", body)
                self.assertEqual(quote["payment_total"], paid)
                body.update(request_key=f"applied-tender-order-{index}", expected_total=quote["grand_total"],
                            expected_payment_total=paid, amount_paid=paid)
                eid = self.create(**body)
                self.assertEqual(self.create(**body), eid)
                detail = self.detail(eid)
                self.assertEqual((detail["financial"]["paid"], detail["financial"]["due"]), (paid, due))
                self.assertEqual([(p["method"], p["amount"]) for p in detail["payments"]], [(method, paid)])
                if due:
                    other = "credit_card" if method == voucher else voucher
                    self.correct(eid, other, mark_paid=True, external_card_confirmed=other == "credit_card")
                    detail = self.detail(eid)
                    self.assertEqual(detail["financial"]["due"], 0)
                    self.assertEqual([(p["method"], p["amount"]) for p in detail["payments"]],
                                     [(method, paid), (other, due)])
        day = detail["financial"]["business_date"]
        report = self.pos.get(self.owner, f"/api/reports/payment-types?period=custom&from={day}&to={day}")
        received = {row["code"]: row["received"] for row in report["summary"]}
        self.assertEqual(received[voucher], 21.40)
        self.assertEqual(received["credit_card"], 21.87)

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
        eid = self.create(payment_method=code, payment={"method": code, "amount": "10.70"})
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

    def test_mark_paid_records_only_remaining_money_once_with_actual_receipt_date(self):
        from unittest.mock import patch
        from app import account_documents, receivables
        eid = self.create(new_customer={"name": "Pay later buyer"}, payment={"method": "cash", "amount": "5"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET created_at='2026-01-01 15:00:00' WHERE entity_id=?", (eid,))
        preview = self.preview(eid)
        self.assertTrue(preview["can_mark_paid"])
        body = {"method": "check", "reason": "Check received today", "digest": preview["digest"], "mark_paid": True}
        with patch.object(self.main, "now_iso", return_value="2026-11-18T20:00:00+00:00"):
            result = self.pos.post(self.owner, f"/api/order/{eid}/payment-type", body)
        self.assertTrue(result["marked_paid"])
        self.pos.post(self.owner, f"/api/order/{eid}/payment-type", body, 409)
        detail = self.detail(eid)
        self.assertEqual((detail["financial"]["paid"], detail["financial"]["due"]), (10.7, 0))
        self.assertEqual([row["amount"] for row in detail["payments"]], [5, 5.7])
        with closing(self.main.get_db()) as db:
            payment = db.execute("SELECT * FROM payments WHERE entity_id=? ORDER BY id DESC", (eid,)).fetchone()
            self.assertEqual(payment["paid_at"], "2026-11-18T20:00:00+00:00")
            self.assertEqual((payment["collection_location_id"], payment["register_id"]), (1, 1))
            report = receivables.Receivables(db, financials.OrderLedger(db))
            documents = account_documents.AccountDocuments(report, f'customer:{detail["customer_id"]}')
            self.assertEqual(documents.paid_invoice(eid)["paid_on"], "2026-11-18")
        report = self.pos.get(self.owner, "/api/reports/payment-types?period=custom&from=2026-11-18&to=2026-11-18")
        self.assertEqual(next(row["received"] for row in report["summary"] if row["code"] == "check"), 5.7)

    def test_ticket_payment_can_keep_existing_type_and_unselected_ticket_can_be_paid(self):
        for missing in (False, True):
            eid = self.create()
            if missing:
                with closing(self.main.get_rw()) as db, db:
                    db.execute("UPDATE orders SET payment_method='recorded',payment_method_print=NULL WHERE entity_id=?", (eid,))
            self.correct(eid, "cash", mark_paid=True)
            detail = self.detail(eid)
            self.assertEqual(len(detail["payments"]), 1)
            self.assertEqual((detail["financial"]["paid"], detail["financial"]["due"]), (10.7, 0))
            self.assertFalse(self.preview(eid)["can_mark_paid"])
            self.correct(eid, "cash", mark_paid=True, status=409)

    def test_house_correction_updates_cached_customer_and_printed_statement_for_zero_payment_ticket(self):
        eid = self.create(new_customer={"name": "Statement buyer", "email": "statement@example.test"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET payment_method='recorded',payment_method_print=NULL,total_paid=0 WHERE entity_id=?", (eid,))
            db.execute("INSERT INTO payments(entity_id,method,amount,source) VALUES (?,'recorded',0,'clone')", (eid,))
        detail = self.detail(eid)
        key = f'customer:{detail["customer_id"]}'
        self.pos.get(self.owner, "/api/customers?q=Statement")
        self.assertEqual(self.owner.get(f"/print/accounts/{key}/receivables").status_code, 404)
        result = self.correct(eid, "house_account")
        self.assertTrue(result["house_charged"])
        self.assertEqual(result["account_key"], key)
        detail = self.detail(eid)
        self.assertEqual(detail["billing_account_key"], key)
        self.assertEqual(detail["billing_account_name"], "Statement buyer")
        self.assertEqual(detail["financial"]["due"], 10.7)
        printed = self.owner.get(f"/print/accounts/{key}/receivables")
        self.assertEqual(printed.status_code, 200, printed.text)
        for value in (detail["increment_id"], "$10.70", "Statement buyer"):
            self.assertIn(value, printed.text)
        self.pos.post(self.owner, "/api/settings", {"smtp_enabled": "1", "smtp_host": "smtp.example.test", "smtp_from_address": "shop@example.test"})
        preview = self.pos.post(self.owner, "/api/receivables/email/preview", {"account_keys": [key]})
        self.assertEqual(preview["rows"][0]["open_balance"], 10.7)
        customer = self.pos.get(self.owner, "/api/customers?q=Statement")
        self.assertEqual(next(row["known_due"] for row in customer["rows"] if row["account_key"] == key), 10.7)
        self.assertFalse(self.preview(eid)["can_mark_paid"])
        self.correct(eid, "house_account", mark_paid=True, status=409)
        self.pos.post(self.owner, f"/api/collections/{eid}", {"method": "cash", "amount": "10.70", "request_key": "house-correct-collected"})
        self.assertEqual(self.detail(eid)["financial"]["due"], 0)
        self.assertEqual(self.owner.get(f"/print/accounts/{key}/receivables").status_code, 404)

    def test_house_correction_rechecks_canonical_customer_identity(self):
        from app import customer_accounts
        eid = self.create(new_customer={"name": "Duplicate buyer"})
        primary_order = self.create(new_customer={"name": "Primary buyer"})
        primary_id = self.detail(primary_order)["customer_id"]
        stale = self.preview(eid)
        with closing(self.main.get_rw()) as db, db:
            customer_accounts.merge(db, primary_id, self.detail(eid)["customer_id"])
        self.pos.post(self.owner, f"/api/order/{eid}/payment-type", {"method": "house_account",
            "reason": "Old customer tab", "digest": stale["digest"]}, 409)
        result = self.correct(eid, "house_account")
        self.assertEqual(result["account_key"], f"customer:{primary_id}")
        self.assertEqual(result["buyer_name"], "Primary buyer")
        self.assertEqual(self.owner.get(f"/print/accounts/customer:{primary_id}/receivables").status_code, 200)

    def test_paid_choice_requires_real_sale_and_active_register(self):
        from dataclasses import replace
        from app import order_payment_type, staff
        eid = self.create(new_customer={"name": "Guard buyer"})
        self.correct(eid, "cash", mark_paid="true", status=400)
        self.correct(eid, "house_account", mark_paid=True, status=409)
        for sql in ("UPDATE orders SET is_draft=1 WHERE entity_id=?",
                    "UPDATE order_items SET voided=1 WHERE entity_id=?"):
            with closing(self.main.get_rw()) as db, db:
                db.execute(sql, (eid,))
            self.assertFalse(self.preview(eid)["can_mark_paid"])
            self.correct(eid, "cash", mark_paid=True, status=409)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE orders SET is_draft=0 WHERE entity_id=?", (eid,))
                db.execute("UPDATE order_items SET voided=0 WHERE entity_id=?", (eid,))
        with closing(self.main.get_db()) as db:
            user = staff.session(db, self.owner.cookies.get(self.main.COOKIE))
        token = staff.CURRENT.set(replace(user, register=None))
        try:
            result = order_payment_type.correct(self.main, eid, {"method": "cash", "reason": "No register",
                "digest": self.preview(eid)["digest"], "mark_paid": True})
            self.assertEqual(result.status_code, 400)
        finally:
            staff.CURRENT.reset(token)
        self.assertEqual(self.detail(eid)["payments"], [])
