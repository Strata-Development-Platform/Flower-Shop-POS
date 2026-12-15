import sqlite3
import subprocess
import unittest
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from app import order_prints, order_ticket, print_contacts, proposal_contracts, receipt_printing as receipt


class PrintingTest(unittest.TestCase):
    def setUp(self):
        self.settings = {"receipt_mode": "network", "receipt_address": "192.168.0.12", "receipt_width": "58",
                         "receipt_drawer": "pin2", "receipt_cut": "1", "shop_name": "Fixture Florist"}
        self.printer = receipt.configuration(self.settings)
        self.order = {
            "entity_id": 1, "increment_id": "1000", "payment_method": "cash", "subtotal": 50,
            "recipient_text": "Sample Recipient\n100 Example Lane", "card_message": "Hello <friend>\nSee you soon!",
            "delivery_instructions": "Ring once.", "delivery_date": "2026-11-15",
            "items": [{"qty": 1, "name": "Example \x1bp bouquet", "subtotal": 50},
                      {"qty": 1, "name": "Voided flowers", "voided": True, "subtotal": 200}],
            "financial": {"tax": 3.50, "invoice_total": 53.50, "paid": 50, "refund": None, "due": 3.50},
        }

    def test_formats_amounts_and_restricts_pulse_to_the_original(self):
        pulse = b"\x1bp\x00\x32\xfa"
        original = receipt.format_receipt(self.printer, self.settings, self.order, cash_drawer=True)
        self.assertTrue(original.endswith(b"\x1dVB\x03" + pulse))
        self.assertEqual(original.count(b"\x1bp"), 1)
        self.assertIn(b"Payment method: Cash", original)
        self.assertIn(b"Total                     $53.50", original)
        self.assertNotIn(b"Voided flowers", original)
        for options in ({}, {"copy": True, "cash_drawer": True}):
            payload = receipt.format_receipt(self.printer, self.settings, self.order, **options)
            self.assertNotIn(b"\x1bp", payload)
        test = receipt.format_receipt(self.printer, self.settings, cash_drawer=True)
        self.assertIn(b"TEST RECEIPT", test)
        self.assertNotIn(b"\x1bp", test)

    def test_browser_receipts_use_posted_amounts_and_shared_branding(self):
        order = {**self.order, "financial": {**self.order["financial"], "kind": "Invoice",
                                             "business_date": "2026-11-12", "delivery_date": "2026-11-15"},
                 "items": [{"name": "<Sample arrangement>", "qty": 1, "row_total": 50},
                           {"name": "Voided flowers", "voided": True}]}
        settings = {**self.settings, "has_shop_logo": True}
        html = receipt.browser_receipt(settings, order=order)
        self.assertIn("max-width:58mm", html)
        self.assertIn("/api/settings/shop-logo", html)
        self.assertIn("&lt;Sample arrangement&gt;", html)
        self.assertIn("$53.50", html)
        self.assertNotIn("Voided flowers", html)
        record = receipt.browser_receipt(settings, activity={"customer_name": "Example buyer",
                                         "payment_date": "2026-11-12", "increment_id": "1000",
                                         "method": "Check", "amount_cents": 2500})
        self.assertIn("Amount applied to this invoice</th><td>$25.00", record)
        self.assertNotIn("Total payment", record)

    def test_printer_configuration_requires_local_address_or_safe_queue(self):
        self.assertFalse(receipt.enabled({}))
        for address in ("169.254.169.254", "127.0.0.1", "8.8.8.8", "host.example", "192.168.0.12:9100"):
            with self.assertRaises(ValueError):
                receipt.configuration({**self.settings, "receipt_address": address})
        with self.assertRaises(ValueError):
            receipt.configuration({"receipt_mode": "cups", "receipt_queue": "-bad argument"})

    def test_thermal_receipt_renders_the_uploaded_logo_without_changing_drawer_rules(self):
        logo = BytesIO()
        Image.new("RGBA", (400, 100), "black").save(logo, format="PNG")
        payload = receipt.format_receipt(self.printer, self.settings, self.order, copy=True, logo=logo.getvalue())
        self.assertIn(b"\x1ba\x01\x1dv0\x00\x20\x00\x40\x00", payload)
        self.assertIn(b"PAYMENT RECEIPT COPY", payload)
        self.assertNotIn(b"\x1bp", payload)
        self.assertEqual(receipt.logo_commands(b"invalid", self.printer.columns), b"")

    def test_distinguishes_connection_error_from_possible_send(self):
        with patch.object(receipt.socket, "create_connection", side_effect=ConnectionRefusedError):
            with self.assertRaises(receipt.PrinterError) as error:
                receipt.send(self.printer, b"receipt")
            self.assertFalse(error.exception.uncertain)
        with patch.object(receipt.socket, "create_connection") as connect:
            connect.return_value.sendall.side_effect = TimeoutError
            with self.assertRaises(receipt.PrinterError) as error:
                receipt.send(self.printer, b"receipt")
            self.assertTrue(error.exception.uncertain)
            connect.assert_called_once_with(("192.168.0.12", 9100), timeout=receipt.TIMEOUT)

    def test_passes_esc_pos_bytes_to_cups(self):
        printer = receipt.configuration({"receipt_mode": "cups", "receipt_queue": "Counter_Thermal"})
        with patch.object(receipt.subprocess, "run") as run:
            receipt.send(printer, b"\x1b@test")
            args, kwargs = run.call_args
            self.assertEqual(args[0][:5], ["lp", "-d", "Counter_Thermal", "-o", "raw"])
            self.assertEqual(kwargs["input"], b"\x1b@test")
            run.side_effect = subprocess.TimeoutExpired(args[0], receipt.TIMEOUT)
            with self.assertRaises(receipt.PrinterError) as error:
                receipt.send(printer, b"receipt")
            self.assertTrue(error.exception.uncertain)

    def test_receipt_intent_is_additive_for_existing_databases(self):
        with sqlite3.connect(":memory:") as con:
            con.execute("CREATE TABLE orders(entity_id INTEGER PRIMARY KEY)")
            con.execute("INSERT INTO orders VALUES (1), (2)")
            self.assertIsNone(receipt.status(con, 1))
            receipt.create_intent(con, 2)
            self.assertIsNone(receipt.status(con, 1))
            self.assertEqual(receipt.status(con, 2), "pending")

    def test_ticket_keeps_prices_off_enclosure_and_driver_slip(self):
        html = order_ticket.render(self.order, {**self.settings, "ticket_offset_x_mm": "2", "ticket_offset_y_mm": "-3"})
        self.assertIn("left:2mm;top:-3mm", html)
        self.assertIn("Legal · Landscape · 100%", html)
        self.assertIn("Delivery signature", html)
        self.assertIn("$53.50", html)
        enclosure = html.split('aria-label="Enclosure card"', 1)[1].split("</section>", 1)[0]
        driver = html.split('class="panel driver"', 1)[1].split("</section>", 1)[0]
        self.assertIn("Hello &lt;friend&gt;\nSee you soon!", enclosure)
        self.assertIn("100 Example Lane", driver)
        self.assertIn("Ring once.", driver)
        self.assertNotIn("$", enclosure + driver)
        self.assertNotIn("Voided flowers", html)
        with self.assertRaises(ValueError):
            order_ticket.validate_settings({"ticket_offset_x_mm": "8"})

    def test_lower_ticket_header_matches_requested_fulfillment_format(self):
        order = {**self.order, "order_type": "Phone / Delivery", "delivery_date": "2026-12-18",
                 "shipping_name": "Jack Gallant", "increment_id": "1000052540"}
        html = order_ticket.render(order, self.settings)
        self.assertIn('Delivery - Friday, Dec. 18, 2026 - Jack Gallant</span> <span class="ticket-reference">#1000052540</span>', html)
        order.update(order_type="Phone / Pickup", channel_suffix="PU", pickup_time="15:30")
        self.assertIn("Pickup - Friday, Dec. 18, 2026 · 3:30 PM - Jack Gallant",
                      order_ticket.shop_copy_heading(order))
        order.update(shipping_name=None, sender_text="Pickup Buyer\n12 Buyer Lane\n8035550100")
        self.assertIn("3:30 PM - Pickup Buyer", order_ticket.shop_copy_heading(order))
        order.update(order_type="Phone / Delivery", channel_suffix="", delivery_date=None, delivery_date_disp=None,
                     shipping_name="<Recipient>")
        self.assertIn("Delivery - Date not recorded - &lt;Recipient&gt;", order_ticket.render(order, self.settings))

    def test_ticket_has_larger_defaults_and_formats_top_card_addresses(self):
        settings = {**self.settings, "shop_addr1": "12 Shop Lane, Example, SC, 29115",
                    "shop_phone": "Phone: 803-555-0100", "shop_website": "shop.example.test",
                    "shop_email": "hello@example.test"}
        order = {**self.order, "sympathy_acknowledgment": "Jordan Example\nWillow Home & Co.\n"
                 "42 Example Lane, Example, SC 29115\n\nHome: (803) 555-0123 / 803-555-0145 (Cell)\n"
                 "+1 803-555-0160 ext. 2 - Work\n803-555-0180 803-555-0190"}
        ticket = order_ticket.render(order, settings)
        for expected in ("--shop-size:12pt", "--ack-size:14pt", "--message-size:20pt", "--message-weight:normal", "/static/order-ticket.js"):
            self.assertIn(expected, ticket)
        envelope = ticket.split('class="panel address"')[1].split("</section>")[0]
        ack = ticket.split('class="panel acknowledgment"')[1].split("</section>")[0]
        self.assertIn('<div class="card-content"><div class="return-address">', envelope)
        self.assertIn("<div>12 Shop Lane</div><div>Example, SC 29115</div>", envelope)
        self.assertIn("803-555-0100", envelope)
        for card in (envelope, ack):
            self.assertIn('<div class="shop-name">Fixture Florist</div><div>shop.example.test</div><div>12 Shop Lane</div>', card)
            self.assertEqual(card.count("shop.example.test"), 1)
            self.assertNotIn("hello@example.test", card)
        self.assertNotIn("<h2>", ack)
        self.assertIn("12 Shop Lane", ack)
        self.assertIn("803-555-0100", ack)
        self.assertIn("shop.example.test", ack)
        self.assertIn(order_ticket.field(order["sympathy_acknowledgment"]), ack)

    def test_imported_contact_breaks_are_used_across_order_prints(self):
        recipient = ["Taylor Example", "Magnolia & Sons", "55 Venue Avenue", "Suite 4",
                     "Example, SC 29115", "United States", "803-555-0145"]
        sender = ["Jordan Example", "Willow & Co.", "12 Shop Lane", "Example, SC 29115",
                  "4111-1111-1111-1111 01-30 123"]
        order = {**self.order, "source": "archive", "billing_name": "Jordan Example Willow & Co.",
                 "shipping_name": "Taylor Example", "billing_addr_raw": "12 Shop Lane, Example, SC, 29115",
                 "shipping_addr_raw": "55 Venue Avenue\nSuite 4, Example, SC, 29115",
                 "sender_text": " ".join([*sender[:-1], "sender@example.test", sender[-1]]), "sender_lines": sender,
                 "sender_email": "sender@example.test", "recipient_text": " ".join(recipient),
                 "recipient_lines": recipient}
        ticket = order_ticket.render(order, self.settings)
        address = ticket.split('class="contact-address destination">', 1)[1].split("</address>", 1)[0]
        self.assertEqual(address, "Taylor Example<br>Magnolia &amp; Sons<br>55 Venue Avenue<br>Suite 4<br>Example, SC 29115<br>803-555-0145")
        self.assertIn("Example, SC 29115<br>803-555-0145", ticket)
        self.assertIn("Jordan Example<br>Willow &amp; Co.<br>12 Shop Lane", ticket)
        self.assertIn("sender@example.test", ticket)
        self.assertNotIn("4111", ticket)
        for view in ("invoice", "workorder"):
            html = order_prints.render(order, self.settings, view, show_sender=True)
            self.assertIn(address, html)
            self.assertIn("Jordan Example<br>Willow &amp; Co.<br>12 Shop Lane", html)
            self.assertNotIn("4111", html)

    def test_address_fallbacks_preserve_edits_and_split_known_company(self):
        order = {"shipping_name": "Taylor Example", "shipping_addr_raw": "55 Venue Avenue,Example,South Carolina,29115",
                 "recipient_text": "Updated Recipient\nNew Chapel\n8 New Road", "recipient_lines": ["Old Recipient"]}
        self.assertEqual(print_contacts.order_contact(order, "recipient").postal,
                         ("Updated Recipient", "New Chapel", "8 New Road"))
        order["recipient_text"] = "Taylor Example Magnolia Chapel 55 Venue Avenue,Example,South Carolina,29115"
        self.assertEqual(print_contacts.order_contact(order, "recipient").postal,
                         ("Taylor Example", "Magnolia Chapel", "55 Venue Avenue", "Example, South Carolina 29115"))
        contact = print_contacts.profile_contact("Jordan Example, Willow & Co.", "Willow & Co.",
                                                 "Willow & Co.<br>12 Shop Lane<br>Example, SC 29115",
                                                 company_first=True)
        self.assertEqual(contact.postal, ("Willow & Co.", "Jordan Example", "12 Shop Lane", "Example, SC 29115"))

    def test_proposal_print_separates_customer_business_and_address(self):
        proposal = {"title": "Sample event", "entity_id": 1, "source": "clone"}
        contract = {"customer": {"name": "Jordan Example", "company": "Willow & Co.",
                                 "address": "12 Shop Lane,Example,SC,29115", "email": "buyer@example.test"}}
        html = proposal_contracts.render(proposal, contract, [], [], self.settings)
        self.assertIn("Jordan Example<br>Willow &amp; Co.<br>12 Shop Lane<br>Example, SC 29115<br>buyer@example.test", html)

    def test_configured_brand_and_each_card_are_printed_in_their_own_panel(self):
        order = {**self.order, "order_date_disp": "2026-11-10", "payment_method_print": "Cash",
                 "sympathy_acknowledgment": "Acknowledge <sender>\n42 Example Lane",
                 "card_message": "\n\nHello <friend>\r\n\r\nWith love,\r  Sam & Jo <br>\n",
                 "items": [{"qty": 2, "name": "Lilies", "category": "Sympathy", "price": 25,
                            "tax": 3.50, "row_total": 53.50}]}
        html = order_ticket.render(order, {**self.settings, "shop_website": "shop.example.test", "has_shop_logo": True,
                                           "ticket_shop_size": "11", "ticket_ack_font": "georgia",
                                           "ticket_message_font": "verdana", "ticket_message_size": "16",
                                           "ticket_message_weight": "bold"})
        self.assertIn("--ack-font:Georgia, serif", html)
        self.assertIn("--shop-size:11pt", html)
        self.assertIn("--message-size:16pt", html)
        self.assertIn("--message-font:Verdana, sans-serif", html)
        self.assertIn("--message-weight:bold", html)
        ack = html.split('class="panel acknowledgment"')[1].split("</section>")[0]
        message = html.split('class="panel enclosure"')[1].split("</section>")[0]
        store = html.split('class="panel store"')[1].split("</section>")[0]
        envelope = html.split('class="panel address"')[1].split("</section>")[0]
        self.assertIn("/api/settings/shop-logo", envelope)
        self.assertIn(self.settings["shop_name"], envelope)
        self.assertIn("/api/settings/shop-logo", ack)
        self.assertIn(self.settings["shop_name"], ack)
        self.assertIn("shop.example.test", ack)
        self.assertIn("Acknowledge &lt;sender&gt;\n42 Example Lane", ack)
        self.assertNotIn("Hello", ack)
        self.assertNotIn("Example Lane", message)
        formatted = "\n\nHello &lt;friend&gt;\n\nWith love,\n  Sam &amp; Jo &lt;br&gt;\n"
        self.assertIn(f'<div class="card-content lines">{formatted}</div>', message)
        self.assertIn(f'<div class="lines" data-shop-message>{formatted}</div>', store)
        self.assertIn("<td>2</td><td>Lilies</td><td>Sympathy</td><td>$25.00</td><td>$3.50</td><td>$53.50</td>", store)
        self.assertIn("Ordered</b> 2026-11-10", store)
        self.assertIn('Delivery - Sunday, Nov. 15, 2026</span> <span class="ticket-reference">#1000</span>', store)
        self.assertIn("Payment method</b> Cash", store)
        with self.assertRaises(ValueError):
            order_ticket.validate_settings({"ticket_shop_font": "sans-serif;display:none"})
        self.assertEqual(order_ticket.setting_controls("ticket_message_weight"),
                         {"options": [("normal", "Regular"), ("bold", "Bold")]})
        with self.assertRaisesRegex(ValueError, "Choose Regular or Bold"):
            order_ticket.validate_settings({"ticket_message_weight": "bold;display:none"})


if __name__ == "__main__":
    unittest.main()


class TicketCenteringTest(unittest.TestCase):
    def test_acknowledgment_logo_is_left_of_shop_contact_information_in_rendered_card(self):
        fixture = PrintingTest("runTest")
        fixture.setUp()
        self.settings, self.order = fixture.settings, fixture.order
        import base64
        from pathlib import Path
        from weasyprint import HTML

        logo = BytesIO()
        Image.new("RGB", (240, 120), "green").save(logo, format="PNG")
        settings = {**self.settings, "has_shop_logo": True, "shop_addr1": "12 Shop Lane",
                    "shop_addr2": "Example, SC 29115", "shop_phone": "803-555-0100",
                    "shop_email": "hello@example.test", "shop_website": "shop.example.test"}
        source = order_ticket.render({**self.order, "sympathy_acknowledgment": "Sender Name\n42 Sender Road\nExample, SC 29115"}, settings)
        ack = source.split('class="panel acknowledgment"')[1].split("</section>")[0]
        self.assertEqual(ack.count("/api/settings/shop-logo"), 1)
        self.assertIn('class="ack-brand"', ack)
        self.assertIn('class="ack-shop-info"', ack)
        self.assertNotIn("hello@example.test", ack)
        self.assertIn("shop.example.test", ack)
        self.assertIn("12 Shop Lane", ack)
        self.assertIn("803-555-0100", ack)
        source = source.replace('<link rel="stylesheet" href="/static/order-ticket.css">',
                                "<style>" + Path("app/static/order-ticket.css").read_text() + "</style>")
        source = source.replace("/api/settings/shop-logo", "data:image/png;base64," + base64.b64encode(logo.getvalue()).decode())
        rendered = HTML(string=source).render()
        self.assertEqual(len(rendered.pages), 1)

        def boxes(box):
            yield box
            for child in box.all_children():
                yield from boxes(child)

        panel = next(box for box in boxes(rendered.pages[0]._page_box) if box.element is not None
                     and box.element.get("class") == "panel acknowledgment")
        contents = list(boxes(panel))
        image = next(box for box in contents if box.element is not None and box.element.get("class") == "shop-logo")
        info = next(box for box in contents if box.element is not None and box.element.get("class") == "ack-shop-info")
        sender = next(box for box in contents if box.element is not None and box.element.get("class") == "lines ack-text")
        self.assertAlmostEqual(info.style["font_size"], 10)  # 7.5 pt in CSS pixels
        self.assertEqual(sender.style["font_weight"], 700)
        self.assertLess(image.position_x + image.width, info.position_x)
        self.assertLess(max(image.position_y + image.height, info.position_y + info.height), sender.position_y)
        blank = order_ticket.render(self.order, settings).split('class="panel acknowledgment"')[1].split("</section>")[0]
        self.assertNotIn("ack-brand", blank)

    def test_rendered_card_centers_match_each_card_with_and_without_printer_shift(self):
        from pathlib import Path
        from weasyprint import HTML

        def boxes(box):
            yield box
            for child in box.all_children():
                yield from boxes(child)

        for shift in ("0", "3"):
            with self.subTest(shift=shift):
                source = order_ticket.calibration_ticket({"ticket_offset_x_mm": shift, "ticket_offset_y_mm": shift})
                source = source.replace('<link rel="stylesheet" href="/static/order-ticket.css">',
                    "<style>" + Path("app/static/order-ticket.css").read_text() + "</style>")
                rendered = HTML(string=source).render()
                self.assertEqual(len(rendered.pages), 1)
                panels = [box for box in boxes(rendered.pages[0]._page_box) if box.element is not None
                          and box.element.get("class") in {"panel address", "panel acknowledgment", "panel enclosure"}]
                self.assertEqual(len(panels), 3)
                for index, panel in enumerate(sorted(panels, key=lambda box: box.position_x)):
                    shift_px = float(shift) * 96 / 25.4
                    self.assertAlmostEqual(panel.border_width(), 14 * 96 / 3, places=2)
                    self.assertAlmostEqual(panel.position_x + panel.border_width() / 2,
                                           (index + .5) * 14 * 96 / 3 + shift_px, places=2)
                    self.assertAlmostEqual(panel.position_y + panel.border_height() / 2,
                                           3.5 * 96 / 2 + shift_px, places=2)
                    child = panel.all_children()[0]
                    matrix = child.transformation_matrix
                    center_x = child.position_x + child.width / 2 + matrix[2][0]
                    center_y = child.position_y + child.height / 2 + matrix[2][1]
                    self.assertAlmostEqual(center_x, panel.position_x + panel.border_width() / 2, places=2)
                    self.assertAlmostEqual(center_y, panel.position_y + panel.border_height() / 2, places=2)


class TicketEnteredTextTest(unittest.TestCase):
    def test_explicit_acknowledgment_and_message_whitespace_are_retained_and_escaped(self):
        raw = "\n  Sender Name\n\n\t12 Example Lane, Example, SC 29115\nPhone: x  /  cell: y\n<em>Literal text</em>\n"
        self.assertEqual(order_ticket.acknowledgment_text(raw), raw)
        self.assertEqual(order_ticket.acknowledgment_text(raw.replace("\n", "\r\n")), raw)
        self.assertIsNone(order_ticket.acknowledgment_text("  \n "))
        fixture = PrintingTest("runTest")
        fixture.setUp()
        source = order_ticket.render({**fixture.order, "sympathy_acknowledgment": raw, "card_message": raw}, fixture.settings)
        for panel in ("acknowledgment", "enclosure"):
            card = source.split(f'class="panel {panel}"', 1)[1].split("</section>", 1)[0]
            self.assertIn("\n  Sender Name\n\n\t12 Example Lane", card)
            self.assertIn("Phone: x  /  cell: y", card)
            self.assertIn("&lt;em&gt;Literal text&lt;/em&gt;\n", card)

    def test_bottom_summary_boxes_keep_instructions_visible_and_separate_from_products(self):
        from pathlib import Path
        from weasyprint import HTML
        source = order_ticket.calibration_ticket({}).replace('<link rel="stylesheet" href="/static/order-ticket.css">',
            "<style>" + Path("app/static/order-ticket.css").read_text() + "</style>")
        page = HTML(string=source).render().pages[0]._page_box
        def walk(box):
            yield box
            for child in box.all_children():
                yield from walk(child)
        all_boxes = list(walk(page))
        store = next(box for box in all_boxes if box.element is not None and box.element.get("class") == "panel store")
        summary = next(box for box in all_boxes if box.element is not None and box.element.get("class") == "shop-summary")
        instructions = next(box for box in all_boxes if box.element is not None and box.element.get("class") == "shop-instructions")
        self.assertGreaterEqual(instructions.position_y, summary.position_y + summary.border_height())
        self.assertLessEqual(instructions.position_y + instructions.border_height(), store.position_y + store.border_height())
        self.assertAlmostEqual(instructions.border_box_y() + instructions.border_height(),
                               store.border_box_y() + store.border_height(), delta=1)
        driver = next(box for box in all_boxes if box.element is not None and box.element.get("class") == "driver-details")
        driver_notes = next(box for box in all_boxes if box.element is not None and box.element.get("class") == "driver-instructions")
        self.assertAlmostEqual(driver_notes.border_box_y() + driver_notes.border_height(),
                               driver.border_box_y() + driver.border_height(), delta=1)
        self.assertAlmostEqual(driver.style['font_size'], 16 * 96 / 72)
        self.assertIn('--driver-size:18pt', order_ticket.calibration_ticket({"ticket_driver_size": "18"}))
        with self.assertRaises(ValueError):
            order_ticket.validate_settings({"ticket_driver_size": "9"})
        self.assertIn('class="summary-box summary-message"', source)
        self.assertIn('class="summary-box summary-finance"', source)
