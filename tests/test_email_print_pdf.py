"""Actual PDF attachments and matching print/email document content."""
from contextlib import closing, nullcontext
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from pypdf import PdfReader

import test_locations
from app import print_documents, shop_branding


class EmailPrintPdfTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.pos.post(self.owner, "/api/settings", {"smtp_enabled": "1", "smtp_host": "smtp.example.test",
            "smtp_from_address": "shop@example.test", "shop_name": "Fictional Flower Shop"})
        image = BytesIO()
        Image.new("RGB", (100, 40), "#225342").save(image, format="PNG")
        self.logo = image.getvalue()
        with closing(self.main.get_rw()) as db, db:
            shop_branding.save_logo(db, "image/png", self.logo)
        self.eid = self.order()
        self.key = "customer:" + str(self.pos.get(self.owner, f"/api/order/{self.eid}")["customer_id"])

    def order(self, **extra):
        return self.pos.post(self.owner, "/api/orders", {"charge_to_house_account": True,
            "new_customer": {"name": "Fictional Buyer", "email": "buyer@example.test", "street": "123 Customer Road",
                             "city": "Orangeburg", "state": "SC", "zip": "29115"},
            "items": [{"name": "Roses & Vase", "price": "20"}], "delivery_charge": "5", **extra})["entity_id"]

    def email(self, scope):
        relay = Mock()
        preview_url, send_url = "/api/receivables/email/preview", "/api/receivables/email/send"
        preview = self.pos.post(self.owner, preview_url, scope)
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)):
            result = self.pos.post(self.owner, send_url, {**scope, "digest": preview["digest"], "request_key": f"{self.request_number:032x}"})
        self.assertEqual(result["sent"], [self.key])
        return relay.send_message.call_args.args[0]

    @property
    def request_number(self):
        self._number = getattr(self, "_number", 1000000000000000) + 1
        return self._number

    def attachment(self, message):
        attachments = list(message.iter_attachments())
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_content_type(), "application/pdf")
        data = attachments[0].get_content()
        self.assertTrue(data.startswith(b"%PDF-"))
        return attachments[0], data, PdfReader(BytesIO(data))

    def assert_same_printed_pdf(self, expected, actual):
        first, second = PdfReader(BytesIO(expected)), PdfReader(BytesIO(actual))
        self.assertEqual(len(first.pages), len(second.pages))
        for left, right in zip(first.pages, second.pages):
            self.assertEqual(tuple(left.mediabox), tuple(right.mediabox))
            self.assertEqual(left.extract_text(), right.extract_text())
            self.assertEqual(left.get_contents().get_data(), right.get_contents().get_data())
            self.assertEqual([image.data for image in left.images], [image.data for image in right.images])

    def test_proposal_email_previews_and_sends_the_matching_contract_once(self):
        pid = self.pos.post(self.owner, "/api/proposals", {"type": "wedding", "title": "Sample Wedding",
            "new_customer": {"name": "Fictional Client", "email": "client@example.test"}})["entity_id"]
        with closing(self.main.get_rw()) as db, db:
            for title, include in (("Ceremony inspiration", 1), ("Internal design notes", 0)):
                db.execute("""INSERT INTO proposal_images
                    (proposal_id,title,caption,include_in_contract,content_type,image) VALUES(?,?,?,?,?,?)""",
                    (pid, title, "", include, "image/png", self.logo))
        path = f"/api/proposal/{pid}/email"
        first = self.pos.post(self.owner, path + "/preview", {})
        self.assertEqual(first["rows"][0]["email"], "client@example.test")
        scope = {"recipient_email": "alternate@example.test"}
        preview = self.pos.post(self.owner, path + "/preview", scope)
        self.assertEqual(preview["rows"][0]["email"], "alternate@example.test")
        body = {**scope, "digest": preview["digest"], "request_key": "f" * 32}
        relay = Mock()
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)):
            result = self.pos.post(self.owner, path + "/send", body)
            self.assertEqual(result["sent"], [f"proposal:{pid}"])
            self.assertEqual(self.pos.post(self.owner, path + "/send", body), result)
        relay.send_message.assert_called_once()
        message = relay.send_message.call_args.args[0]
        self.assertEqual(str(message["To"]), "alternate@example.test")
        plain = message.get_body(preferencelist=("plain",)).get_content().strip()
        self.assertEqual(plain, "Fictional Flower Shop has prepared a proposal for your event. Please see the attached PDF.")
        self.assertIsNone(message.get_body(preferencelist=("html",)))
        _, attachment, pdf = self.attachment(message)
        download = self.owner.get(f"/print/proposal/{pid}/contract?format=pdf")
        self.assertEqual(download.headers["content-type"], "application/pdf")
        self.assert_same_printed_pdf(download.content, attachment)
        self.assertGreaterEqual(len(pdf.pages), 3)  # Wedding cover, contract, and reference photos.
        self.assertTrue(list(pdf.pages[0].images))
        self.assertTrue(list(pdf.pages[-1].images))
        text = " ".join(page.extract_text() for page in pdf.pages)
        self.assertIn("Ceremony inspiration", text)
        self.assertNotIn("Internal design notes", text)
        self.assertNotIn("Print / Save as PDF", text)
        stale = self.pos.post(self.owner, path + "/preview", scope)
        self.assertEqual(self.owner.put(f"/api/proposal/{pid}", json={"title": "Changed proposal"}).status_code, 200)
        self.pos.post(self.owner, path + "/send", {**scope, "digest": stale["digest"], "request_key": "e" * 32}, 409)
        self.pos.post(self.owner, "/api/receivables/email/preview", {"document": "proposal", "proposal_id": pid}, 400)

    def test_proposal_email_obeys_location_and_event_permissions(self):
        pid = self.pos.post(self.owner, "/api/proposals", {"type": "event", "title": "Sample Event",
            "new_customer": {"name": "Fictional Client", "email": "client@example.test"}})["entity_id"]
        other, _, _ = self.pos.add_staff("other-event-user", [(self.pos.branch, "events")])
        sales, _, _ = self.pos.add_staff("sales-user", [(1, "sales")])
        self.assertEqual(other.post(f"/api/proposal/{pid}/email/preview", json={}).status_code, 403)
        self.assertEqual(sales.post(f"/api/proposal/{pid}/email/preview", json={}).status_code, 403)

    def test_receipt_email_matches_print_and_requires_confirmation_for_another_copy(self):
        eid = self.order(charge_to_house_account=False, payment={"method": "cash", "amount": "26.40"},
                         recipient_email="gift@example.test")
        path = f"/api/order/{eid}/email-receipt"
        with patch.object(self.main.smtp_relay, "connected") as connected:
            first = self.pos.post(self.owner, path + "/preview", {})
            self.assertEqual(first["rows"][0]["email"], "buyer@example.test")
            self.assertIsNone(first["rows"][0]["previous_receipt"])
            connected.assert_not_called()
            self.pos.post(self.owner, path + "/preview", {"recipient_email": "invalid"}, 400)
            body = {"digest": first["digest"], "request_key": "f" * 32}
            self.pos.post(self.owner, path + "/send", {**body, "recipient_email": "other@example.test"}, 409)
            result = self.pos.post(self.owner, path + "/send", body)
            self.assertEqual(result["sent"], [f"order-receipt:{eid}"])
            self.assertEqual(self.pos.post(self.owner, path + "/send", body), result)
            self.pos.post(self.owner, path + "/send", {**body, "request_key": "e" * 32}, 409)
            another = self.pos.post(self.owner, path + "/preview", {})
            self.assertEqual(another["rows"][0]["previous_receipt"]["state"], "sent")
            send = connected.return_value.__enter__.return_value.send_message
            send.assert_called_once()
            message = send.call_args.args[0]
        self.assertEqual(message["To"], "buyer@example.test")
        self.assertNotIn("gift@example.test", message.get_body(("plain",)).get_content())
        self.assertNotIn("Print / Save as PDF", message.get_body(("html",)).get_content())
        attachment, data, pdf = self.attachment(message)
        self.assertEqual(attachment.get_filename(), f"receipt-{eid}.pdf")
        self.assertIn("Roses & Vase", pdf.pages[0].extract_text())
        printed = self.owner.get(f"/print/{eid}/receipt")
        with closing(self.main.get_db()) as db:
            source = print_documents.printable_html(db, printed.text)
        self.assert_same_printed_pdf(print_documents.pdf_bytes(source), data)

    def test_receipt_email_one_time_address_and_order_access(self):
        eid = self.order(new_customer={"name": "Buyer without email"}, recipient_email="gift@example.test")
        path = f"/api/order/{eid}/email-receipt"
        other, _, _ = self.pos.add_staff("other-shop", [(self.pos.branch, "sales")])
        designer, _, _ = self.pos.add_staff("designer", [(1, "designer")])
        cashier, _, _ = self.pos.add_staff("receipt-sales", [(1, "sales")])
        for user in (designer, other):
            for op in ("preview", "send"):
                self.pos.post(user, path + "/" + op, {}, 403)
        self.pos.post(self.owner, "/api/receivables/email/preview", {"document": "order_receipt", "order_id": eid}, 400)
        self.assertIsNone(self.pos.post(cashier, path + "/preview", {})["rows"][0]["email"])
        scope = {"recipient_email": "other@example.test"}
        preview = self.pos.post(cashier, path + "/preview", scope)
        relay = Mock()
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)):
            self.pos.post(cashier, path + "/send", {**scope, "digest": preview["digest"], "request_key": "a" * 32})
        message = relay.send_message.call_args.args[0]
        self.assertEqual(message["To"], "other@example.test")
        self.assertIn("Balance due", message.get_body(("plain",)).get_content())
        self.assertFalse(self.pos.get(self.owner, f"/api/order/{eid}")["receipt_email"])
        self.pos.post(self.owner, "/api/settings", {"smtp_enabled": "0"})
        self.assertIn("Network & email", self.pos.post(cashier, path + "/preview", {}, 400)["error"])
        self.pos.post(self.owner, "/api/settings", {"smtp_enabled": "1"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET detail_status='Cancelled' WHERE entity_id=?", (eid,))
        self.pos.post(self.owner, path + "/preview", scope, 400)

    def test_receipt_preview_warns_about_automatic_delivery_and_blocks_test_orders(self):
        self.pos.post(self.owner, "/api/settings", {"auto_email_receipts": "1"})
        eid = self.order(charge_to_house_account=False, payment={"method": "cash", "amount": "10"})
        path = f"/api/order/{eid}/email-receipt/preview"
        preview = self.pos.post(self.owner, path, {})
        self.assertEqual(preview["rows"][0]["previous_receipt"]["state"], "queued")
        self.assertEqual(len(self.pos.queued_receipts()), 1)
        with closing(self.main.get_rw()) as db, db:
            db.execute("""INSERT INTO cardpointe_test_accounts(customer_id,created_by,created_at)
                          SELECT customer_id,1,'2026-11-02' FROM orders WHERE entity_id=?""", (eid,))
            db.execute("""INSERT INTO cardpointe_test_account_orders(entity_id,customer_id)
                          SELECT entity_id,customer_id FROM orders WHERE entity_id=?""", (eid,))
        self.pos.post(self.owner, path, {}, 400)

    def test_order_invoice_email_matches_print_for_unpaid_and_paid_invoices(self):
        relay = Mock()
        path = f"/api/order/{self.eid}/email-invoice"
        scope = {"recipient_email": "alternate@example.test"}
        first = self.pos.post(self.owner, path + "/preview", scope)
        self.assertEqual(first["rows"][0]["account_email"], "buyer@example.test")
        self.assertEqual(first["rows"][0]["email"], "alternate@example.test")
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)):
            for idx, paid in enumerate((False, True)):
                if paid:
                    self.pos.post(self.owner, f"/api/collections/{self.eid}", {"amount": "26.40", "method": "cash", "request_key": "invoice-email-payment"})
                    self.pos.post(self.owner, path + "/send", {**scope, "digest": first["digest"], "request_key": "7" * 32}, 409)
                preview = self.pos.post(self.owner, path + "/preview", scope)
                body = {**scope, "digest": preview["digest"], "request_key": f"{idx + 10:032x}"}
                result = self.pos.post(self.owner, path + "/send", body)
                self.assertEqual(result["sent"], [f"order-invoice:{self.eid}"])
                self.assertEqual(self.pos.post(self.owner, path + "/send", body), result)
                message = relay.send_message.call_args.args[0]
                self.assertEqual(str(message["To"]), "alternate@example.test")
                _, attachment, pdf = self.attachment(message)
                printed = self.owner.get(f"/print/{self.eid}/invoice")
                self.assertEqual(printed.status_code, 200)
                with closing(self.main.get_db()) as db:
                    source = print_documents.printable_html(db, printed.text)
                self.assert_same_printed_pdf(print_documents.pdf_bytes(source), attachment)
                self.assertEqual("Paid on" in "\n".join(page.extract_text() for page in pdf.pages), paid)
            self.assertEqual(relay.send_message.call_count, 2)

    def test_order_invoice_email_respects_order_permissions_and_location(self):
        other, _, _ = self.pos.add_staff("invoice-other-branch", [(self.pos.branch, "sales")])
        designer, _, _ = self.pos.add_staff("invoice-designer", [(1, "designer")])
        path = f"/api/order/{self.eid}/email-invoice/preview"
        self.assertEqual(other.post(path, json={}).status_code, 403)
        self.assertEqual(designer.post(path, json={}).status_code, 403)
        self.pos.post(self.owner, "/api/receivables/email/preview", {"document": "order_invoice", "order_id": self.eid}, 400)
        self.pos.post(self.owner, "/api/receivables/email/preview", {"document": []}, 400)

    def test_statement_uses_same_document_for_print_pdf_and_formatted_email(self):
        scope = {"account_keys": [self.key]}
        with patch.object(print_documents, "pdf_bytes") as render:
            one = self.pos.post(self.owner, "/api/receivables/email/preview", scope)
            two = self.pos.post(self.owner, "/api/receivables/email/preview", scope)
            render.assert_not_called()
        self.assertEqual(one["digest"], two["digest"])
        message = self.email(scope)
        _, data, pdf = self.attachment(message)
        text = "\n".join(page.extract_text() for page in pdf.pages)
        html = message.get_body(preferencelist=("html",)).get_content()
        plain = message.get_body(preferencelist=("plain",)).get_content()
        for content in (text, html, plain):
            for value in ("Fictional Flower Shop", "Fictional Buyer", "123 Customer Road", "Roses", "$26.40"):
                self.assertIn(value, content)
            self.assertNotIn("Print / Save as PDF", content)
        self.assertIn("style=", html)
        self.assertIn("cid:pos-image-", html)
        self.assertNotIn(shop_branding.LOGO_URL, html)
        self.assertTrue(any(part.get_content_type() == "image/png" and part.get_content() == self.logo for part in message.walk()))
        self.assertEqual(float(pdf.pages[0].mediabox.width), 612)
        self.assertEqual(float(pdf.pages[0].mediabox.height), 792)
        download = self.owner.get(f"/print/accounts/{self.key}/receivables?format=pdf")
        self.assertEqual(download.status_code, 200, download.text[:100])
        self.assertEqual(download.headers["content-type"], "application/pdf")
        self.assert_same_printed_pdf(data, download.content)

    def test_statement_option_attaches_only_this_accounts_unpaid_and_partially_paid_invoices(self):
        cid = int(self.key.split(":")[1])
        second = self.order(customer_id=cid, new_customer=None)
        paid = self.order(customer_id=cid, new_customer=None)
        other = self.order(new_customer={"name": "Other Private Buyer", "email": "other@example.test"})
        self.pos.post(self.owner, f"/api/collections/{self.eid}", {"amount": "10", "method": "cash", "request_key": "invoice-copy-partial"})
        self.pos.post(self.owner, f"/api/collections/{paid}", {"amount": "26.40", "method": "cash", "request_key": "invoice-copy-paid"})
        scope = {"account_keys": [self.key], "include_unpaid_invoices": True}
        with patch.object(print_documents, "pdf_bytes") as render:
            preview = self.pos.post(self.owner, "/api/receivables/email/preview", scope)
            render.assert_not_called()
        self.assertEqual(preview["rows"][0]["unpaid_invoice_count"], 2)
        message = self.email(scope)
        attachments = list(message.iter_attachments())
        self.assertEqual({part.get_filename() for part in attachments}, {
            "statement-" + self.key.replace(":", "-") + ".pdf",
            f"unpaid-invoice-{self.eid}.pdf", f"unpaid-invoice-{second}.pdf"})
        self.assertNotIn(f"unpaid-invoice-{paid}.pdf", [part.get_filename() for part in attachments])
        self.assertNotIn(f"unpaid-invoice-{other}.pdf", [part.get_filename() for part in attachments])
        for part in attachments:
            self.assertEqual(part.get_content_type(), "application/pdf")
            text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(part.get_content())).pages)
            self.assertIn("Fictional Buyer", text)
            self.assertNotIn("Other Private Buyer", text)
            if part.get_filename() == f"unpaid-invoice-{self.eid}.pdf":
                self.assertIn("$16.40", text)
                self.assertIn("$26.40", text)
                self.assertNotIn("Paid on", text)
                self.assertNotIn("Paid · date unavailable", text)

    def test_shared_inbox_receives_separate_statements_and_account_specific_attachments(self):
        other = self.order(new_customer={"name": "Second Distinct Buyer", "email": "buyer@example.test"})
        other_key = "customer:" + str(self.pos.get(self.owner, f"/api/order/{other}")["customer_id"])
        self.assertNotEqual(other_key, self.key)
        scope = {"account_keys": [self.key, other_key], "include_unpaid_invoices": True}
        preview = self.pos.post(self.owner, "/api/receivables/email/preview", scope)
        self.assertEqual([row["unpaid_invoice_count"] for row in preview["rows"]], [1, 1])
        self.assertEqual([row["reason"] for row in preview["rows"]], [None, None])
        relay = Mock()
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)):
            result = self.pos.post(self.owner, "/api/receivables/email/send", {
                **scope, "digest": preview["digest"], "request_key": "6" * 32})
        self.assertCountEqual(result["sent"], [self.key, other_key])
        self.assertEqual(relay.send_message.call_count, 2)
        expected_accounts = {
            f"statement-{self.key.replace(':', '-')}.pdf": ("Fictional Buyer", "Second Distinct Buyer"),
            f"statement-{other_key.replace(':', '-')}.pdf": ("Second Distinct Buyer", "Fictional Buyer"),
        }
        for call in relay.send_message.call_args_list:
            message = call.args[0]
            self.assertEqual(str(message["To"]), "buyer@example.test")
            parts = list(message.iter_attachments())
            self.assertEqual(len(parts), 2)
            expected, excluded = expected_accounts.pop(parts[0].get_filename())
            for part in parts:
                text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(part.get_content())).pages)
                self.assertIn(expected, text)
                self.assertNotIn(excluded, text)

    def test_approved_statement_batch_resumes_without_second_send_request(self):
        self.pos.post(self.owner, "/api/settings", {"smtp_limit_per_minute": "1"})
        self.order(new_customer={"name": "Later Buyer", "email": "later@example.test"})
        scope = {"all_open": True}
        endpoint = "/api/receivables/email"
        preview = self.pos.post(self.owner, endpoint + "/preview", scope)
        body = {**scope, "digest": preview["digest"], "request_key": "e" * 32}
        status_url = "/api/email/batches/" + body["request_key"]
        other, _, _ = self.pos.add_staff("email-status-other", [(1, "sales")])
        relay = Mock()
        now = [1000.]
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)), patch.object(
                self.main.statement_email, "time", SimpleNamespace(time=lambda: now[0])):
            initial = self.pos.post(self.owner, endpoint + "/send", body)
            self.assertEqual((len(initial["sent"]), len(initial["queued"])), (1, 1))
            self.assertEqual(self.pos.get(self.owner, status_url), initial)
            self.assertEqual(other.get(status_url).status_code, 404)
            now[0] += 61
            self.main.statement_email.dispatch(self.main)
            completed = self.pos.get(self.owner, status_url)
            self.assertEqual((len(completed["sent"]), completed["queued"]), (2, []))
            self.assertEqual(self.pos.post(self.owner, endpoint + "/send", body), completed)
            self.assertCountEqual([str(call.args[0]["To"]) for call in relay.send_message.call_args_list],
                                  ["buyer@example.test", "later@example.test"])

    def test_statement_attachment_choice_and_invoice_edits_invalidate_the_preview(self):
        endpoint = "/api/receivables/email/preview"
        scope = {"account_keys": [self.key], "include_unpaid_invoices": True}
        preview = self.pos.post(self.owner, endpoint, scope)
        with patch.object(self.main.smtp_relay, "connected") as connect:
            self.pos.post(self.owner, "/api/receivables/email/send", {
                **scope, "include_unpaid_invoices": False, "digest": preview["digest"], "request_key": "8" * 32}, 409)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE order_items SET name='Updated arrangement' WHERE entity_id=?", (self.eid,))
            changed = self.pos.post(self.owner, endpoint, scope)
            self.assertNotEqual(changed["digest"], preview["digest"])
            self.pos.post(self.owner, "/api/receivables/email/send", {
                **scope, "digest": preview["digest"], "request_key": "9" * 32}, 409)
            connect.assert_not_called()
        self.pos.post(self.owner, endpoint, {**scope, "include_unpaid_invoices": "yes"}, 400)
        self.pos.post(self.owner, endpoint, {"document": "ledger", "account_key": self.key,
                                           "include_unpaid_invoices": True}, 400)

    def test_unpaid_invoice_pdf_failure_does_not_email_the_statement_on_its_own(self):
        scope = {"account_keys": [self.key], "include_unpaid_invoices": True}
        preview = self.pos.post(self.owner, "/api/receivables/email/preview", scope)
        with patch.object(print_documents, "pdf_bytes", side_effect=[b"%PDF-placeholder", ValueError("Invoice render failed")]), patch.object(
                self.main.smtp_relay, "connected") as connect:
            result = self.pos.post(self.owner, "/api/receivables/email/send", {
                **scope, "digest": preview["digest"], "request_key": "7" * 32})
            connect.assert_not_called()
        self.assertEqual(result["sent"], [])
        self.assertEqual(result["failed"], [self.key])

    def test_ledger_and_paid_invoice_include_print_information_and_pdf(self):
        self.pos.post(self.owner, f"/api/collections/{self.eid}", {"amount": "26.40", "method": "check", "request_key": "pdf-full-payment-key"})
        for kind in ("ledger", "paid_invoice"):
            scope = {"document": kind, "account_key": self.key, **({"invoice_id": self.eid} if kind == "paid_invoice" else {})}
            message = self.email(scope)
            _, data, pdf = self.attachment(message)
            text = "\n".join(page.extract_text() for page in pdf.pages)
            html = message.get_body(preferencelist=("html",)).get_content()
            self.assertIn("Fictional Buyer", text)
            self.assertIn("$26.40", text)
            if kind == "paid_invoice":
                self.assertIn("Paid on", text)
                self.assertIn("Roses &amp; Vase", html)
            else:
                self.assertIn("Payment (Check)", text)
                self.assertIn("Current verified house-account balance: $0.00", text)
            query = f"kind={kind}&format=pdf" + (f"&invoice_id={self.eid}" if kind == "paid_invoice" else "")
            download = self.owner.get(f"/print/accounts/{self.key}/document?{query}")
            self.assertEqual(download.status_code, 200)
            self.assert_same_printed_pdf(data, download.content)

    def test_pdf_failure_does_not_open_smtp_or_send_partial_email(self):
        scope = {"account_keys": [self.key]}
        preview = self.pos.post(self.owner, "/api/receivables/email/preview", scope)
        with patch.object(print_documents, "pdf_bytes", side_effect=ValueError("Missing renderer")), patch.object(
                self.main.smtp_relay, "connected") as connect:
            result = self.pos.post(self.owner, "/api/receivables/email/send", {
                **scope, "digest": preview["digest"], "request_key": "f" * 32})
            connect.assert_not_called()
        self.assertEqual(result["sent"], [])
        self.assertEqual(result["failed"], [self.key])
        self.assertIn("PDF", result["issue"])

    def test_pdf_creation_happens_after_the_database_write_transaction(self):
        original = print_documents.pdf_bytes
        def render(source):
            with closing(self.main.get_rw()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE settings SET value=value WHERE key='shop_name'")
            return original(source)
        with patch.object(print_documents, "pdf_bytes", side_effect=render):
            self.email({"account_keys": [self.key]})

    def test_downloads_enforce_document_ownership_and_resource_fetching_is_private(self):
        other = self.order(new_customer={"name": "Different Buyer", "email": "different@example.test"})
        other_key = "customer:" + str(self.pos.get(self.owner, f"/api/order/{other}")["customer_id"])
        self.pos.post(self.owner, f"/api/collections/{self.eid}", {"amount": "26.40", "method": "check", "request_key": "pdf-privacy-full-payment"})
        response = self.owner.get(f"/print/accounts/{other_key}/document?kind=paid_invoice&invoice_id={self.eid}&format=pdf")
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("Fictional Buyer", response.text)
        self.assertEqual(self.pos.client().get(f"/print/accounts/{self.key}/document?kind=ledger&format=pdf").status_code, 303)
        for url in ("http://127.0.0.1:1/private", "file:///etc/passwd"):
            with self.assertRaises(ValueError):
                print_documents.pdf_bytes(f'<html><body><img src="{url}"></body></html>')

    def test_multipage_statement_retains_every_invoice_and_total(self):
        cid = int(self.key.split(":")[1])
        references = [self.pos.get(self.owner, f"/api/order/{self.eid}")["increment_id"]]
        for number in range(18):
            eid = self.order(customer_id=cid, new_customer=None,
                             items=[{"name": f"Seasonal arrangement and vase number {number}", "price": "20"}])
            references.append(self.pos.get(self.owner, f"/api/order/{eid}")["increment_id"])
        message = self.email({"account_keys": [self.key]})
        _, _, pdf = self.attachment(message)
        self.assertGreater(len(pdf.pages), 1)
        text = "\n".join(page.extract_text() for page in pdf.pages)
        for reference in references:
            self.assertIn(reference, text)
        self.assertIn("$501.60", text)

    def test_bulk_statement_pdf_attachments_remain_customer_specific(self):
        other = self.order(new_customer={"name": "Second Distinct Buyer", "email": "second@example.test"})
        other_key = "customer:" + str(self.pos.get(self.owner, f"/api/order/{other}")["customer_id"])
        scope = {"account_keys": [self.key, other_key]}
        preview = self.pos.post(self.owner, "/api/receivables/email/preview", scope)
        relay = Mock()
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)):
            result = self.pos.post(self.owner, "/api/receivables/email/send", {
                **scope, "digest": preview["digest"], "request_key": "b" * 32})
        self.assertCountEqual(result["sent"], [self.key, other_key])
        for call in relay.send_message.call_args_list:
            message = call.args[0]
            _, _, pdf = self.attachment(message)
            text = "\n".join(page.extract_text() for page in pdf.pages)
            if str(message["To"]) == "buyer@example.test":
                self.assertIn("Fictional Buyer", text)
                self.assertNotIn("Second Distinct Buyer", text)
            else:
                self.assertIn("Second Distinct Buyer", text)
                self.assertNotIn("Fictional Buyer", text)
