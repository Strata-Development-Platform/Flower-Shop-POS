"""Hosted website billing is validated before sending and stays out of gateway evidence."""
import json
import sqlite3
import unittest
from unittest.mock import Mock

from app import cardpointe, cardpointe_execution, gateway_attempts, storefront_payments


class StorefrontBillingTests(unittest.TestCase):
    def setUp(self):
        self.raw = {"name": "Sender Cardholder", "billing_street": "19 Billing Lane",
                    "billing_unit": "Apt 2", "billing_city": "Sample", "billing_state": "VA",
                    "billing_postal": "23181-1234", "billing_country": "United States",
                    "recipient": "Different Recipient", "address": "90 Delivery Road",
                    "recipient_postal": "90210", "cvv": "987", "token": "9000000000000000"}
        self.billing = {"name": "Sender Cardholder", "address": "19 Billing Lane", "address2": "Apt 2",
                        "city": "Sample", "region": "VA", "postal": "231811234", "country": "US"}

    def test_only_sender_structured_billing_is_normalized(self):
        self.assertEqual(storefront_payments.billing_details(self.raw, required=True), self.billing)
        for country in ("", "US", "usa", "United States of America", "U.S."):
            self.assertEqual(storefront_payments.billing_details(
                {**self.raw, "billing_country": country}, required=True), self.billing)
        non_us = storefront_payments.billing_details(
            {**self.raw, "billing_country": "ca", "billing_postal": "K1A 0B1"}, required=True)
        self.assertEqual((non_us["country"], non_us["postal"]), ("CA", "K1A0B1"))

    def test_new_production_quote_requires_structured_billing_without_using_delivery(self):
        raw = {"name": "Sender", "billing_address": "19 Billing Lane, Sample VA 23181",
               "address": "90 Delivery Road", "recipient_fields": {"street": "90 Delivery Road",
               "city": "Sample", "state": "VA", "postal": "23181"}}
        with self.assertRaises(ValueError):
            storefront_payments.billing_details(raw, required=True)
        self.assertIsNone(storefront_payments.billing_details(raw, required=False))

    def test_gateway_name_is_bounded_without_changing_order_contact_or_address(self):
        name = "Alexandra Elizabeth Longfamilyname"
        raw = {**self.raw, "name": name}
        billing = storefront_payments.billing_details(raw, required=True)
        self.assertEqual(billing["name"], name[:30])
        self.assertEqual(raw["name"], name)
        self.assertEqual(billing["address"], self.raw["billing_street"])
        with self.assertRaises(ValueError):
            storefront_payments.billing_details({**raw, "billing_street": "Very long billing street address"}, required=True)

    def test_invalid_billing_is_rejected_without_echoing_private_values(self):
        for field, value in (("billing_street", "x" * 31), ("billing_city", "x" * 31),
                             ("billing_state", "x" * 21), ("billing_postal", "private"),
                             ("billing_country", "Unrecognized Country"), ("name", "private\nname")):
            with self.subTest(field=field):
                with self.assertRaises(ValueError) as error:
                    storefront_payments.billing_details({**self.raw, field: value}, required=True)
                self.assertNotIn(value, str(error.exception))

    def test_auth_payload_contains_only_documented_billing_fields(self):
        gateway = cardpointe.CardPointe("example", "123", "fixture-user", "fixture-password")
        gateway._request = Mock(return_value={})
        gateway.authorize(token="9000000000000000", cents=1000, order_id="website-test",
                          expiry="1230", ecommerce=True, billing=self.billing)
        gateway._request.assert_called_once_with("auth", {"account": "9000000000000000",
            "amount": "10.00", "orderid": "website-test", "capture": "Y", "expiry": "1230",
            "ecomind": "E", **self.billing})

    def test_auth_rejects_payment_fields_in_billing_and_non_ecommerce_billing(self):
        gateway = cardpointe.CardPointe("example", "123", "fixture-user", "fixture-password")
        gateway._request = Mock()
        base = {"token": "9000000000000000", "cents": 1000, "order_id": "website-test"}
        for extra in ({"cvv2": "987"}, {"account": "4111111111111111"}, {"merchid": "456"},
                      {"avsresp": "Y"}, {"capture": "N"}):
            with self.assertRaises(ValueError):
                gateway.authorize(**base, ecommerce=True, billing={**self.billing, **extra})
        with self.assertRaises(ValueError):
            gateway.authorize(**base, billing=self.billing)
        gateway._request.assert_not_called()


class StorefrontBillingExecutionTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        gateway_attempts.initialize(self.db)
        self.row = gateway_attempts.prepare(self.db, checkout_key="website-billing-001",
            provider="cardpointe", merchant="123", environment="production", amount_cents=1000,
            actor="1", context_hash="a" * 64)
        self.gateway = Mock(merchant_id="123", base="https://example.cardconnect.com/cardconnect/rest/")
        self.billing = {"name": "Private Cardholder", "address": "19 Private Billing Lane",
                        "city": "Private Town", "region": "VA", "postal": "23181", "country": "US"}

    def test_validation_precedes_attempt_claim_and_processor_call(self):
        for value in ({**self.billing, "cvv": "987"}, {**self.billing, "postal": "bad"}):
            with self.assertRaises(ValueError):
                cardpointe_execution.execute(self.db, self.gateway, self.row["id"],
                    token="9000000000000000", expiry="1230", environment="production",
                    ecommerce=True, billing=value)
        self.assertEqual(gateway_attempts.get(self.db, self.row["id"])["status"], "pending")
        self.gateway.authorize.assert_not_called()

    def test_billing_is_sent_once_and_not_copied_to_logs_or_attempt_evidence(self):
        self.gateway.authorize.return_value = {"respcode": "12", "resptext": "private response",
            "account": "4111111111111111", "cvv": "private-cvv-response", **self.billing}
        with self.assertLogs(cardpointe_execution.__name__) as logs:
            result = cardpointe_execution.execute(self.db, self.gateway, self.row["id"],
                token="9000000000000000", expiry="1230", environment="production",
                ecommerce=True, billing=self.billing)
        self.assertEqual(result["status"], "review")
        self.assertEqual(self.gateway.authorize.call_args.kwargs["billing"], self.billing)
        cardpointe_execution.execute(self.db, self.gateway, self.row["id"],
            token="9000000000000000", expiry="1230", environment="production",
            ecommerce=True, billing=self.billing)
        self.gateway.authorize.assert_called_once()
        evidence = json.dumps(result) + " ".join(logs.output)
        for private in ("Private Cardholder", "19 Private Billing Lane", "Private Town", "private response",
                        "4111111111111111", "9000000000000000", "private-cvv-response"):
            self.assertNotIn(private, evidence)
