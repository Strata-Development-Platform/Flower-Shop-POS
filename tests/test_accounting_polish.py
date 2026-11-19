"""Money movement classification, readable customer documents and MIME wire format."""
from contextlib import closing, nullcontext
from email import policy
from email.parser import BytesParser
from io import BytesIO
import unittest
from unittest.mock import Mock, patch

from pypdf import PdfReader

import test_locations
from app import account_documents, financials, print_documents, receivables


class AccountingPolishTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner

    def order(self, **extra):
        return self.pos.post(self.owner, "/api/orders", {"payment_method": "cash",
            "new_customer": {"name": "Document Buyer", "email": "buyer@example.test"},
            "items": [{"name": "Rose arrangement", "qty": 2, "price": "10"}], "delivery_charge": "0", **extra})["entity_id"]

    def report(self, name, query=""):
        return self.pos.get(self.owner, f"/api/reports/{name}{query}")

    def test_unpaid_archive_refunds_and_rejected_orders_do_not_inflate_cash_totals(self):
        unpaid = self.order()
        rejected = self.order()
        header_only = self.order()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET source='archive',total_paid=0,total_refunded=21.4 WHERE entity_id=?", (unpaid,))
            db.execute("UPDATE orders SET detail_status='Rejected',total_paid=0,total_refunded=21.4 WHERE entity_id=?", (rejected,))
            db.execute("UPDATE orders SET source='archive',total_paid=21.4,total_refunded=21.4 WHERE entity_id=?", (header_only,))
            ledger = financials.OrderLedger(db)
            self.assertEqual(ledger.entries[header_only]["refund"], 0)
            self.assertEqual(ledger.entries[header_only]["reported_refund"], 2140)
            self.assertEqual(ledger.entries[unpaid]["reported_refund"], 2140)
            self.assertEqual(ledger.entries[unpaid]["refund"], 0)
            self.assertIn("Reported refund needs proof of money returned", ledger.entries[unpaid]["flags"])
            self.assertEqual(ledger.entries[rejected]["kind"], "Cancelled")
        summary = self.report("pos-summary")
        metrics = {metric["label"]: metric["value"] for metric in summary["metrics"]}
        self.assertEqual(metrics["POS money returned"], 0)
        refunds = self.report("refunds-voids")
        kinds = {row["entity_id"]: row["activity"] for row in refunds["rows"]}
        self.assertEqual(kinds[rejected], "Canceled / rejected")
        self.assertIn("review", kinds[unpaid])
        self.assertEqual(self.report("summary")["totals"]["refunds"], 0)

    def test_real_money_returned_is_retained_even_after_ticket_cancellation(self):
        eid = self.order(payment={"method": "cash", "amount": "21.40"})
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        payment = detail["checkout_refundable"][0]
        self.pos.post(self.owner, f"/api/order/{eid}/refund", {"payment_id": payment["id"], "cents": 2140,
            "reason": "Customer paid before cancellation; money returned", "request_key": "polish-real-refund-key"})
        self.pos.post(self.owner, f"/api/order/{eid}/status", {"status": "Cancelled"})
        report = self.report("refunds-voids")
        returned = [row for row in report["rows"] if row["activity"] == "Money returned"]
        self.assertEqual([row["amount"] for row in returned], [21.4])
        self.assertEqual(report["metrics"][0]["value"], 21.4)
        metrics = {row["label"]: row["value"] for row in self.report("pos-summary")["metrics"]}
        self.assertEqual((metrics["Total invoiced"], metrics["POS money received"], metrics["POS money returned"]), (0, 21.4, 21.4))

    def test_current_aging_uses_due_dates_and_verified_balances_and_scopes_location(self):
        eid = self.order(charge_to_house_account=True, payment_method="house_account")
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET house_account_due_date='2026-10-01' WHERE entity_id=?", (eid,))
        report = self.report("ar-aging", "?as_of=2026-11-18")
        row = next(row for row in report["rows"] if row["name"] == "Document Buyer")
        self.assertEqual((row["days_31_60"], row["balance"]), (21.4, 21.4))
        self.pos.post(self.owner, f"/api/collections/{eid}", {"method": "check", "amount": "5", "request_key": "polish-aging-partial"})
        self.assertEqual(self.report("ar-aging", "?as_of=2026-11-18")["rows"][0]["balance"], 16.4)
        self.pos.get(self.owner, "/api/reports/ar-aging?as_of=bad-date", 400)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET selling_location_id=2 WHERE entity_id=?", (eid,))
        self.assertEqual(self.report("ar-aging")["rows"], [])

    def test_statement_quantities_and_structured_ledger_match_print_pdf(self):
        eid = self.order(charge_to_house_account=True, payment_method="house_account")
        cid = self.pos.get(self.owner, f"/api/order/{eid}")["customer_id"]
        self.pos.post(self.owner, f"/api/collections/{eid}", {"amount": "5", "method": "check", "request_key": "polish-ledger-payment"})
        statement = self.owner.get(f"/print/accounts/customer:{cid}/receivables")
        self.assertIn("Rose arrangement x 2", statement.text)
        ledger = self.owner.get(f"/print/accounts/customer:{cid}/document?kind=ledger")
        for text in ("Invoice balance", "Payments / credits", "Payment (Check)", "$16.40", "not a running total"):
            self.assertIn(text, ledger.text)
        self.assertNotIn(" | Total", ledger.text)
        pdf = self.owner.get(f"/print/accounts/customer:{cid}/document?kind=ledger&format=pdf")
        text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
        self.assertIn("Rose arrangement x 2", text)
        self.assertIn("Payment (Check)", text)
        self.assertIn("$16.40", text)

    def test_serialized_email_body_is_readable_and_boundaries_are_compliant(self):
        from PIL import Image
        from app import shop_branding
        eid = self.order(charge_to_house_account=True, payment_method="house_account")
        cid = self.pos.get(self.owner, f"/api/order/{eid}")["customer_id"]
        image = BytesIO()
        Image.new("RGB", (80, 30), "#225342").save(image, format="PNG")
        with closing(self.main.get_rw()) as db, db:
            shop_branding.save_logo(db, "image/png", image.getvalue())
        self.pos.post(self.owner, "/api/settings", {"smtp_enabled": "1", "smtp_host": "smtp.example.test", "smtp_from_address": "shop@example.test"})
        scope = {"account_keys": [f"customer:{cid}"]}
        preview = self.pos.post(self.owner, "/api/receivables/email/preview", scope)
        relay = Mock()
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)):
            self.pos.post(self.owner, "/api/receivables/email/send", {**scope, "digest": preview["digest"], "request_key": "c" * 32})
        sent = relay.send_message.call_args.args[0]
        parsed = BytesParser(policy=policy.default).parsebytes(sent.as_bytes(policy=policy.SMTP))
        self.assertEqual(parsed.get_content_type(), "multipart/mixed")
        for part in parsed.walk():
            self.assertEqual(part.defects, [])
            if part.is_multipart():
                self.assertLessEqual(len(part.get_boundary()), 70)
            if part.get_content_type() == "multipart/related":
                self.assertEqual(part.get_param("type"), "text/html")
                self.assertEqual(part.get_param("start"), part.get_payload()[0]["Content-ID"])
        for kind in ("plain", "html"):
            body = parsed.get_body(preferencelist=(kind,)).get_content()
            self.assertIn("Please find your document below", body)
            self.assertIn("Rose arrangement x 2", body)
        self.assertEqual([part.get_content_type() for part in parsed.iter_attachments()], ["application/pdf"])

    def test_pos_reports_respect_role_and_date_filters(self):
        self.order(payment={"method": "cash", "amount": "21.40"})
        worker, _, _ = self.pos.add_staff("polish-designer", [(1, "designer")])
        for name in ("pos-summary", "refunds-voids", "ar-aging"):
            self.pos.get(worker, f"/api/reports/{name}", 403)
        report = self.report("pos-summary", "?from=2000-01-01&to=2000-01-01")
        self.assertTrue(all(metric["value"] == 0 for metric in report["metrics"]))
        self.assertEqual(report["rows"], [])
        self.assertEqual(report["print_shop"]["name"], "Flower Shop POS")


    def test_provider_and_automatic_standing_entries_are_not_shop_money_received(self):
        provider = self.order(payment={"method": "cash", "amount": "21.40"})
        automatic = self.order(payment={"method": "cash", "amount": "21.40"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET payment_method='fsn-provider' WHERE entity_id=?", (provider,))
            db.execute("UPDATE orders SET order_type='Subscription / Standing Order' WHERE entity_id=?", (automatic,))
            db.execute("UPDATE payments SET method='recorded' WHERE entity_id=?", (automatic,))
        summary = self.report("pos-summary")
        metrics = {row["label"]: row["value"] for row in summary["metrics"]}
        self.assertEqual(metrics["POS money received"], 0)
