import json
import os
from pathlib import Path
import smtplib
import socket
import sqlite3
import ssl
import stat
import tempfile
import unittest
from unittest.mock import call, patch

from app import delivery_routing, network_access, proposal_contracts, smtp_relay


class AdminSettingsTest(unittest.TestCase):
    def test_lan_mode_is_local_and_disables_invoice_links(self):
        for host in ("192.168.1.1", "10.50.0.3", "172.31.4.2", "::ffff:192.168.4.4", "fd00::2", "::1"):
            self.assertTrue(network_access.is_local(host))
        for host in ("example.test", "100.64.1.1", "198.51.100.1", "::ffff:8.8.8.8", "169.254.1.1", None):
            self.assertFalse(network_access.is_local(host))
        with patch.dict(os.environ, {"POS_ACCESS_MODE": "lan_http"}):
            self.assertEqual(network_access.mode({}), "lan_http")
            self.assertEqual(network_access.mode({"access_mode": "https"}), "https")
        self.assertFalse(network_access.invoice_payment_links_allowed("lan_http", "https"))
        self.assertFalse(network_access.invoice_payment_links_allowed("https", "http"))
        self.assertTrue(network_access.invoice_payment_links_allowed("https", "https"))

    def test_smtp_password_is_private_and_preserves_input(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "relay-secret"
            smtp_relay.save_password(path, " fixture password ")
            self.assertEqual(smtp_relay.read_password(path), " fixture password ")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            smtp_relay.save_password(path, "replacement")
            self.assertEqual(smtp_relay.read_password(path), "replacement")
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_smtp_checks_tls_before_auth_and_does_not_send(self):
        settings = {"smtp_host": "smtp.example.test", "smtp_from_address": "sales@example.test", "smtp_username": "shop"}
        with patch.object(smtp_relay.smtplib, "SMTP") as connect:
            relay = connect.return_value.__enter__.return_value
            relay.ehlo.return_value = (250, b"fixture")
            smtp_relay.test_connection(settings, "fixture password")
            connect.assert_called_once_with("smtp.example.test", 587, timeout=5)
            self.assertEqual([entry[0] for entry in relay.method_calls], ["starttls", "ehlo", "login"])
            self.assertEqual(relay.method_calls[-1], call.login("shop", "fixture password"))
        with self.assertRaises(ValueError):
            smtp_relay.validated_settings({**settings, "smtp_security": "plain"})
        lan = smtp_relay.validated_settings({"smtp_host": "10.0.0.5", "smtp_security": "plain"})
        self.assertEqual(lan["smtp_host"], "10.0.0.5")


    def test_smtp_opening_tls_supports_ssl_alias_and_validates_certificates(self):
        settings = {"smtp_host": "smtp.example.test", "smtp_from_address": "sales@example.test",
                    "smtp_username": "shop", "smtp_security": "ssl"}
        with patch.object(smtp_relay.smtplib, "SMTP_SSL") as implicit, patch.object(smtp_relay.smtplib, "SMTP") as plain:
            relay = implicit.return_value.__enter__.return_value
            relay.ehlo.return_value = (250, b"fixture")
            smtp_relay.test_connection(settings, "fixture password")
            self.assertEqual(implicit.call_args.args, ("smtp.example.test", 465))
            context = implicit.call_args.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, smtp_relay.ssl.CERT_REQUIRED)
            plain.assert_not_called()
            self.assertEqual(relay.method_calls, [call.ehlo(), call.login("shop", "fixture password")])

    def test_smtp_distinguishes_connection_failures_without_exposing_relay_details(self):
        settings = {"smtp_host": "smtp.example.test", "smtp_from_address": "sales@example.test",
                    "smtp_username": "shop", "smtp_security": "tls"}
        detail = "private diagnostic detail"
        failures = [
            (socket.gaierror(detail), "could not resolve the SMTP hostname"),
            (TimeoutError(detail), r"timed out while opening the connection on port 465"),
            (ConnectionRefusedError(detail), "connection was refused on port 465"),
            (ssl.SSLCertVerificationError(detail), "certificate could not be verified"),
            (ssl.SSLError(detail), "TLS handshake failed"),
            (smtplib.SMTPConnectError(421, detail.encode()), r"opening the connection \(SMTP 421\)"),
        ]
        for error, expected in failures:
            with self.subTest(error=type(error).__name__):
                with patch.object(smtplib, "SMTP_SSL", side_effect=error), patch.object(smtplib, "SMTP") as plain:
                    with self.assertRaisesRegex(smtp_relay.RelayError, expected) as caught:
                        smtp_relay.test_connection(settings, "fixture password")
                    plain.assert_not_called()
                self.assertNotIn(detail, str(caught.exception))

    def test_smtp_reports_the_failing_session_step_without_exposing_credentials(self):
        settings = {"smtp_host": "smtp.example.test", "smtp_from_address": "sales@example.test",
                    "smtp_username": "shop"}
        detail = "fixture password"
        failures = [
            ("starttls", smtplib.SMTPNotSupportedError(detail), "did not offer STARTTLS"),
            ("ehlo", smtplib.SMTPServerDisconnected(detail), "closed the connection while checking SMTP capabilities"),
            ("login", smtplib.SMTPNotSupportedError(detail), "did not offer password authentication"),
            ("login", smtplib.SMTPAuthenticationError(535, detail.encode()), "rejected authentication"),
        ]
        for step, error, expected in failures:
            with self.subTest(step=step, error=type(error).__name__), patch.object(smtplib, "SMTP") as connect:
                relay = connect.return_value.__enter__.return_value
                relay.ehlo.return_value = (250, b"fixture")
                getattr(relay, step).side_effect = error
                with self.assertRaisesRegex(smtp_relay.RelayError, expected) as caught:
                    smtp_relay.test_connection(settings, detail)
                self.assertNotIn(detail, str(caught.exception))
                if step != "login":
                    relay.login.assert_not_called()
                relay.send_message.assert_not_called()


class ProposalContractTest(unittest.TestCase):
    def test_terms_and_fee_are_optional_and_use_integer_cents(self):
        with self.assertRaises(ValueError):
            proposal_contracts.contract_terms({"cancellation_fee": "12.34"}, {})
        options = proposal_contracts.contract_terms({"terms": "Owner terms", "cancellation_fee": "12.34",
                                                     "cancellation_notice_days": "7"}, {})
        self.assertEqual(options, {"terms": "Owner terms", "cancellation_fee_cents": 1234, "cancellation_notice_days": 7})
        self.assertIsNone(proposal_contracts.contract_terms({"cancellation_fee": None}, options)["cancellation_notice_days"])

    def test_saved_proposal_terms_and_contact_are_separate_from_template_changes(self):
        with sqlite3.connect(":memory:") as con:
            con.row_factory = sqlite3.Row
            con.execute(proposal_contracts.SCHEMA.read_text())
            con.execute("INSERT INTO proposals(entity_id) VALUES (-1)")
            template = proposal_contracts.templates(con)["wedding"]
            contract = {**template, "terms": "Original terms", "customer": {"name": "Sample Customer"}}
            proposal_contracts.save_contract(con, -1, contract)
            proposal_contracts.save_template(con, "wedding", {**template, "terms": "Changed defaults"})
            self.assertEqual(proposal_contracts.saved_contract(con, -1), contract)
            self.assertEqual(proposal_contracts.templates(con)["wedding"]["terms"], "Changed defaults")

    def test_proposal_print_formats_keep_prices_and_staff_notes_in_their_intended_views(self):
        proposal = {"entity_id": -1, "source": "clone", "title": "Sample dinner",
                    "notes": "Staff setup note", "instructions": "Set up by six", "grand_total": 42, "total_paid_amount": 0}
        contract = {"name": "Dinner", "layout": "dinner", "heading": "Dinner Floral Proposal",
                    "terms": "Customer terms", "shopping_list": "12 stems\n2 vases"}
        items = [{"section_id": 1, "name": "Centerpiece", "qty": 2, "price": 21, "row_total": 42,
                  "description": "Low vase"}]
        sections = [{"id": 1, "name": "Table arrangements"}]
        def render_staff(variant):
            return proposal_contracts.render_staff_copy(proposal, contract, sections, items, {}, variant)

        customer = proposal_contracts.render(proposal, contract, sections, items, {})
        self.assertIn('client-copy dinner', customer)
        self.assertIn("Customer terms", customer)
        self.assertNotIn("Staff setup note", customer)
        self.assertIn("Low vase", render_staff("worksheet"))
        self.assertIn("$21.00", render_staff("worksheet"))
        self.assertNotIn("$21.00", render_staff("itemized"))
        self.assertNotIn("Staff setup note", render_staff("itemized"))
        self.assertIn("<li>12 stems</li>", render_staff("shopping-list"))
        self.assertNotIn("Centerpiece", render_staff("shopping-list"))
        self.assertIn('proposal-cover', proposal_contracts.sample_contract("wedding", {}))
        self.assertIn("Dinner Floral Proposal", proposal_contracts.sample_contract("dinner", {}))

    def test_local_totals_use_quoted_line_prices_and_keep_archive_amounts(self):
        with sqlite3.connect(":memory:") as con:
            con.row_factory = sqlite3.Row
            con.execute(proposal_contracts.SCHEMA.read_text())
            con.execute("CREATE TABLE proposal_items(proposal_id,row_total)")
            con.execute("INSERT INTO proposals(entity_id,source,tax_percentage,labor,grand_total) VALUES (-1,'clone',7,10,0)")
            con.execute("INSERT INTO proposals(entity_id,grand_total) VALUES (2,505)")
            qty, price, total = proposal_contracts.item_amounts("2.5", "19.95")
            self.assertEqual((qty, price, total), (2.5, 19.95, 49.88))
            con.executemany("INSERT INTO proposal_items VALUES (?,?)", [(-1, total), (2, 100)])
            proposal_contracts.recalculate(con, -1)
            proposal_contracts.recalculate(con, 2)
            self.assertEqual(tuple(con.execute("SELECT subtotal,tax_amount,grand_total FROM proposals WHERE entity_id=-1").fetchone()),
                             (49.88, 4.19, 64.07))
            self.assertEqual(con.execute("SELECT grand_total FROM proposals WHERE entity_id=2").fetchone()[0], 505)


class DeliveryRoutingTest(unittest.TestCase):
    def test_quote_uses_explicit_postal_fields_without_guessing_from_venue_names(self):
        fields = {"company": "123 Memorial Chapel", "street": "40 Example Lane", "unit": "Room 12",
                  "city": "Sample City", "state": "SC", "postal": "29000", "country": "US"}
        full = "123 Memorial Chapel\n40 Example Lane\nRoom 12\nSample City, SC 29000\nUS"
        bound, route = delivery_routing.quote_addresses(full, fields)
        self.assertEqual(bound, delivery_routing.address(full))
        self.assertEqual(route, "40 Example Lane, Sample City, SC 29000, US")
        canada = {**fields, "city": "Toronto", "state": "ON", "postal": "M5V 2T6", "country": "Canada"}
        full_ca = full.replace("Sample City, SC 29000\nUS", "Toronto, ON M5V 2T6\nCanada")
        self.assertEqual(delivery_routing.quote_addresses(full_ca, canada)[1], "40 Example Lane, Toronto, ON M5V 2T6, Canada")
        # Older clients and archived single-line addresses retain their existing behavior.
        self.assertEqual(delivery_routing.quote_addresses(full), (bound, bound))

    def setUp(self):
        self.settings = {"delivery_distance_enabled": "1", "delivery_default": "10", "delivery_local_miles": "5",
                         "delivery_extra_mile_fee": "2.50", "delivery_cutoff_miles": "12",
                         "shop_addr1": "10 Shop Lane", "shop_addr2": "Sample City, SC 29000"}
        self.prices = delivery_routing.preferences(self.settings)

    def test_delivery_charge_uses_the_selected_miles_and_outbound_cutoff(self):
        self.assertEqual(delivery_routing.estimate(self.prices, 8046, 9000)["charge"], 10)
        self.assertEqual(delivery_routing.estimate(self.prices, 8047, 9000)["charge"], 12.50)
        result = delivery_routing.estimate(self.prices, 16000, 19000)
        self.assertEqual((result["one_way_miles"], result["round_trip_miles"], result["charge"]), (9.94, 21.75, 22.5))
        self.assertFalse(result["requires_override"])
        self.assertTrue(delivery_routing.estimate(self.prices, 19313, 20000)["requires_override"])
        self.assertEqual(result["mileage_basis"], "one_way")

        round_trip = delivery_routing.preferences({**self.settings, "delivery_mileage_basis": "round_trip"})
        quote = delivery_routing.estimate(round_trip, 16000, 19000)
        self.assertEqual((quote["mileage_basis"], quote["round_trip_miles"], quote["charge"]), ("round_trip", 21.75, 52.50))
        self.assertFalse(quote["requires_override"])
        self.assertTrue(delivery_routing.estimate(round_trip, 19313, 20000)["requires_override"])

        included = delivery_routing.preferences({**self.settings, "delivery_mileage_basis": "round_trip",
                                                  "delivery_local_miles": "22"})
        self.assertEqual(delivery_routing.estimate(included, 16000, 19000)["charge"], 10)
        for invalid in ("invalid", []):
            with self.assertRaisesRegex(ValueError, "one-way or round-trip"):
                delivery_routing.preferences({**self.settings, "delivery_mileage_basis": invalid})

    def test_checkout_binds_delivery_override_to_address_and_saved_rates(self):
        origin = delivery_routing.shop_address(self.settings)
        destination = "40 Example Lane, Sample City, SC 29000"
        old_prices = {key: value for key, value in self.prices.items() if key != "delivery_mileage_basis"}
        token = delivery_routing.make_quote(b"fixture", old_prices, origin, destination, (20000, 21000))
        body = {"shipping_address": destination, "delivery_route_quote": token}
        with self.assertRaisesRegex(ValueError, "confirm the delivery warning"):
            delivery_routing.checkout_quote(body, self.settings, b"fixture")
        body["delivery_route_override"] = True
        result = delivery_routing.checkout_quote(body, self.settings, b"fixture")
        self.assertEqual(result["override_reason"], "Outside delivery area")
        with self.assertRaisesRegex(ValueError, "again"):
            delivery_routing.checkout_quote({**body, "shipping_address": "41 Example Lane"}, self.settings, b"fixture")
        with self.assertRaisesRegex(ValueError, "again"):
            delivery_routing.checkout_quote(body, {**self.settings, "delivery_extra_mile_fee": "3"}, b"fixture")
        with self.assertRaisesRegex(ValueError, "again"):
            delivery_routing.checkout_quote(body, {**self.settings, "delivery_mileage_basis": "round_trip"}, b"fixture")

    def test_only_local_deliveries_require_a_route(self):
        for body in ({"channel_suffix": "PU-HA"}, {"channel_suffix": "Wire Out-HA"},
                     {"order_type": "Phone / Wire Out"}, {"order_type": "Walk-In / Taken"}):
            with self.subTest(body=body):
                self.assertIsNone(delivery_routing.checkout_quote(
                    {**body, "shipping_address": "40 Example Lane"}, self.settings, b"fixture"))
        self.assertTrue(delivery_routing.is_delivery({"order_type": "Subscription / Standing Order"}))

    def test_fetches_both_legs_from_the_routes_api(self):
        with patch.object(delivery_routing, "HTTPSConnection") as connect:
            connection = connect.return_value
            response = connection.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"routes":[{"legs":[{"distanceMeters":1200},{"distanceMeters":2300}]}]}'
            self.assertEqual(delivery_routing.driving_distances("fixture key", "Shop", "Recipient"), (1200, 2300))
            connect.assert_called_once_with("routes.googleapis.com", timeout=5)
            self.assertIn('"intermediates": [{"address": "Recipient"}]', connection.request.call_args.kwargs["body"])
            self.assertEqual(connection.request.call_args.kwargs["headers"]["X-Goog-FieldMask"],
                             "routes.legs.distanceMeters,geocodingResults")
            connection.close.assert_called_once()

    def test_partial_google_geocodes_require_review_instead_of_pricing(self):
        partial = {"partialMatch": True}
        for geocodes, field in (({"intermediates": [partial]}, "delivery"), ({"origin": partial}, "shop")):
            with self.subTest(field=field), patch.object(delivery_routing, "HTTPSConnection") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = json.dumps({
                    "routes": [{"legs": [{"distanceMeters": 1200}, {"distanceMeters": 2300}]}],
                    "geocodingResults": geocodes,
                }).encode()
                with self.assertRaisesRegex(delivery_routing.RouteError, f"part of the {field} address"):
                    delivery_routing.driving_distances("fixture key", "Shop", "Recipient")


if __name__ == "__main__":
    unittest.main()
