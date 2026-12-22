"""Optional staff card entry must leave terminal sales and old funds usable.

These tests run the signed-in POS routes and native order/ledger adapters. The
only processor boundary is a synthetic gateway; no real credentials or cards
are used and no payment request can leave the test process.
"""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from zipfile import ZipFile

import test_locations


class PosCheckoutFixture(unittest.TestCase):
    origin = "https://pos.example.test"
    activation_url = "/api/settings/cardpointe-pos-checkout"
    token = "9000000000000000"

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}))
        for name in (
            "POS_CARDPOINTE_PRODUCTION_ALLOWED", "POS_CARDPOINTE_QUALIFIED_MERCHANT",
            "POS_CARDPOINTE_QUALIFIED_SITE", "POS_CARDPOINTE_UAT_SUBMIT",
            "POS_CARDPOINTE_UAT_PREVIEW", "POS_CARDPOINTE_UAT_TERMINAL",
        ):
            os.environ.pop(name, None)
        fixture = test_locations.LocationTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture, self.main, self.owner = fixture, fixture.main, fixture.owner
        self.guest = fixture.client()
        self.base = Path(self.main.DB).with_name("cardpointe")
        self.enterContext(patch.object(self.main, "CARDPOINTE_CONFIG", self.base))
        self.credentials = {
            "production": {"site": "fts", "merchant_id": "456", "username": "pos-api",
                           "password": "production-fixture-secret"},
            "uat": {"site": "fts-uat", "merchant_id": "123", "username": "test-api",
                    "password": "sandbox-fixture-secret"},
        }
        self.gateways, self.transactions = {}, {}
        for environment, credentials in self.credentials.items():
            self.main.cardpointe_settings.save(self.base, environment, credentials)
            self.gateways[environment] = self.fake_gateway(credentials)
        self.gateway = self.gateways["production"]
        self.gateway_factory = self.enterContext(patch.object(self.main.cardpointe, "CardPointe",
            side_effect=lambda **credentials: self.gateways[
                "uat" if credentials["site"].endswith("-uat") else "production"
            ]))
        self.post("/api/staff/register", {"register_id": 1})
        with closing(self.main.get_rw()) as db, db:
            db.execute("""INSERT INTO catalog(sku,name,price,stock_status,stock_quantity)
                VALUES('POS-FLOWERS','Counter flowers',10,'in-stock',20)""")
        self.assertFalse(self.main.cardpointe_production_enabled())
        self.assertFalse(self.main.CARDPOINTE_PRODUCTION_INTERFACES_READY)

    def fake_gateway(self, credentials):
        gateway = Mock(spec=self.main.cardpointe.CardPointe)
        gateway.merchant_id = credentials["merchant_id"]
        gateway.base = "https://" + credentials["site"] + ".cardconnect.com/cardconnect/rest/"
        gateway.test_connection.return_value = True

        def authorize(**kwargs):
            reference = str(123456789012 + len(self.transactions))
            self.transactions[reference] = {
                "merchid": gateway.merchant_id, "retref": reference, "orderid": kwargs["order_id"],
                "amount": f"{kwargs['cents'] / 100:.2f}", "respstat": "A",
                "setlstat": "Queued for Capture", "voidable": "Y", "refundable": "N",
            }
            return {"merchid": gateway.merchant_id, "retref": reference}

        def inquire_order(order_id):
            return [deepcopy(row) for row in self.transactions.values() if row["orderid"] == order_id]

        def void(reference):
            self.transactions[reference]["setlstat"] = "Voided"
            return {"merchid": gateway.merchant_id, "retref": reference}

        def refund(reference, cents, *, order_id):
            original = self.transactions[reference]
            self.assertEqual(original["merchid"], gateway.merchant_id)
            result = authorize(cents=-cents, order_id=order_id)
            return result

        gateway.authorize.side_effect = authorize
        gateway.inquire.side_effect = lambda reference: deepcopy(self.transactions[reference])
        gateway.inquire_order.side_effect = inquire_order
        gateway.void.side_effect = void
        gateway.refund.side_effect = refund
        return gateway

    def post(self, path, body, *, client=None, status=200):
        result = (client or self.owner).post(path, json=body, headers={"Origin": self.origin})
        self.assertEqual(result.status_code, status, result.text)
        return result.json()

    def activation_body(self, environment="production", **changes):
        credentials = self.credentials[environment]
        return {"environment": environment, "enabled": True,
                "merchant_approved": environment == "production",
                "merchant_id": credentials["merchant_id"], "site": credentials["site"],
                "confirmation": "ACTIVATE POS" if environment == "production" else "", **changes}

    def save(self, body=None, *, client=None, headers=None):
        return (client or self.owner).put(self.activation_url,
            json=self.activation_body() if body is None else body,
            headers={"Origin": self.origin} if headers is None else headers)

    def activate(self, environment="production"):
        result = self.save(self.activation_body(environment))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["enabled"])
        self.assertFalse(self.main.cardpointe_production_enabled())
        return result.json()

    def disable(self, environment="production"):
        result = self.save(self.activation_body(environment, enabled=False,
            merchant_approved=False, confirmation=""))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(result.json()["enabled"])
        return result.json()

    def mode(self, environment):
        result = self.owner.put("/api/settings/cardpointe-mode", json={"environment": environment},
                                headers={"Origin": self.origin})
        self.assertEqual(result.status_code, 200, result.text)

    def state(self):
        result = self.owner.get("/api/settings/cardpointe")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["cache-control"], "no-store")
        return result.json()["pos_checkout"]

    def context(self, scope="order", *, environment="production", client=None):
        path = ("/api/cardpointe/production/context" if environment == "production"
                else "/api/settings/cardpointe/sandbox")
        result = (client or self.owner).get(path + ("?scope=" + scope if scope else ""))
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def order(self, *, client=None, **changes):
        body = {"request_key": uuid4().hex,
                "items": [{"sku": "POS-FLOWERS", "name": "Counter flowers", "qty": "1", "price": "10"}],
                "sender_name": "Fixture Sender", "sender_address": "10 Fixture Lane",
                "sender_phone": "8035550101", "recipient_name": "Fixture Recipient",
                "shipping_address": "20 Fixture Lane", "recipient_phone": "8035550102",
                "order_type": "Walk-In / Taken", "delivery_date": "2026-12-15",
                "delivery_charge": "0", "designer": None, **changes}
        quoted = self.post("/api/orders/quote", body, client=client)
        body["payment"] = {"method": "credit_card", "amount": str(quoted["before_credit_fee"])}
        quoted = self.post("/api/orders/quote", body, client=client)
        return {**body, "expected_total": str(quoted["grand_total"]),
                "expected_payment_total": str(quoted["payment_total"])}

    def cart(self, *, client=None, **changes):
        raw = {"items": [{"sku": "POS-FLOWERS", "name": "Counter flowers", "qty": "1", "price": "10"}],
               "fulfillment": "pickup", "delivery_date": "2026-12-15", "pickup_time": "00:00",
               "sender": {}, "recipient": {}, "delivery_charge": "0", **changes}
        quote = self.post("/api/register/quote", raw, client=client)
        return {**raw, "method": "credit_card", "payment_amount": quote["base_total"],
                "expected_total": quote["credit_total"], "expected_payment_total": quote["credit_total"],
                "request_key": uuid4().hex, "card_confirmed": False}

    def submit(self, body, *, kind="order", token=True, client=None, environment="production", suffix=""):
        if environment == "production":
            path = "/api/" + ("orders" if kind == "order" else "register") + "/cardpointe/production/submit"
            payload = {"checkout": body, "token": self.token if token else None,
                       "expiry": "1230" if token else None}
        else:
            path = "/api/" + ("orders" if kind == "order" else "register") + "/cardpointe/uat-submit"
            payload = {"order": body, "token": self.token if token else None,
                       "expiry": "1230" if token else None}
        return (client or self.owner).post(path + suffix, json=payload, headers={"Origin": self.origin})

    def attempt(self, body):
        with closing(self.main.get_db()) as db:
            row = db.execute("SELECT * FROM gateway_payment_attempts WHERE checkout_key=?",
                             (body["request_key"],)).fetchone()
            return dict(row) if row else None

    def external(self, body, *, kind="order", client=None):
        path = "/api/orders" if kind == "order" else "/api/register/checkout"
        confirmed = {**body, "external_card_confirmed": True}
        if kind == "register":
            confirmed["card_confirmed"] = True
        return (client or self.owner).post(path, json=confirmed, headers={"Origin": self.origin})

    def refund(self, order, *, reference=None):
        with closing(self.main.get_db()) as db:
            payment = db.execute("SELECT id,amount FROM payments WHERE entity_id=?", (order["entity_id"],)).fetchone()
        body = {"gateway_refund": True, "request_key": reference or uuid4().hex,
                "payment_id": payment["id"], "cents": self.main.financials.cents(payment["amount"]),
                "reason": "Fixture return"}
        return self.owner.post(f"/api/order/{order['entity_id']}/refund", json=body,
                               headers={"Origin": self.origin}), body


class ExistingTicketCardTests(PosCheckoutFixture):
    def unpaid(self, **fields):
        body = self.order(**fields)
        for key in ("payment", "expected_total", "expected_payment_total"):
            body.pop(key)
        body["payment_method"] = "cash"
        return self.post("/api/orders", body)["entity_id"]

    def preview_ticket(self, eid):
        result = self.owner.get(f"/api/order/{eid}/payment-type")
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def charge_body(self, eid):
        view = self.preview_ticket(eid)
        self.assertTrue(view["can_mark_paid"])
        self.assertEqual(view["card_processor"]["name"], "CardPointe")
        return {"request_key": uuid4().hex, "digest": view["digest"],
                "reason": "Customer paid existing ticket", "token": self.token, "expiry": "1230"}

    def test_cod_partial_card_receipt_and_replay(self):
        body = self.order(order_type="Walk-In / Pickup", pickup_time="12:00")
        for key in ("payment", "expected_total", "expected_payment_total"):
            body.pop(key)
        body["payment_method"] = "cod"
        eid = self.post("/api/orders", body)["entity_id"]
        self.activate()
        due = self.preview_ticket(eid)["due_cents"]
        payment = self.charge_body(eid)
        payment["received_cents"] = 300
        url = f"/api/order/{eid}/payment-type/card"
        result = self.post(url, payment)
        self.assertFalse(result["marked_paid"])
        self.assertEqual(result["remaining_cents"], due - 300)
        replay = self.post(url, payment)
        self.assertTrue(replay["replayed"])
        self.assertFalse(replay["marked_paid"])
        self.assertEqual(replay["remaining_cents"], due - 300)
        self.gateway.authorize.assert_called_once()

    def test_original_ticket_is_paid_once_and_refund_links_to_original_charge(self):
        eid = self.unpaid()
        self.activate()
        body = self.charge_body(eid)
        url = f"/api/order/{eid}/payment-type/card"
        self.assertTrue(self.post(url, body)["marked_paid"])
        self.assertTrue(self.post(url, body)["replayed"])
        self.gateway.authorize.assert_called_once()
        with closing(self.main.get_db()) as db:
            payment = db.execute("SELECT * FROM payments WHERE entity_id=?", (eid,)).fetchone()
            self.assertEqual(payment["method"], "credit_card")
            self.assertEqual(self.main.financials.OrderLedger(db, entity_id=eid).entries[eid]["due"], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (eid,)).fetchone()[0], 1)
            self.assertEqual(self.attempt(body)["ledger_key"], f"payments:{payment['id']}")
        refund, _ = self.refund({"entity_id": eid})
        self.assertEqual(refund.status_code, 200, refund.text)
        self.gateway.authorize.assert_called_once()

    def test_offline_correction_stays_available_without_a_gateway_charge(self):
        eid = self.unpaid()
        self.activate()
        view = self.preview_ticket(eid)
        body = {"method": "credit_card", "reason": "Already paid on terminal",
                "mark_paid": True, "digest": view["digest"]}
        url = f"/api/order/{eid}/payment-type"
        self.post(url, body, status=409)
        self.assertTrue(self.post(url, {**body, "external_card_confirmed": True})["marked_paid"])
        self.gateway.authorize.assert_not_called()
        self.assertIsNone(self.preview_ticket(eid)["card_processor"])

    def test_uncertain_original_payment_blocks_other_corrections_and_recovers_without_recharge(self):
        from app.cardpointe import GatewayUncertain
        eid = self.unpaid()
        self.activate()
        body = self.charge_body(eid)
        url = f"/api/order/{eid}/payment-type/card"
        authorize = self.gateway.authorize.side_effect
        def lost_response(**kwargs):
            authorize(**kwargs)
            raise GatewayUncertain("Synthetic connection loss")
        self.gateway.authorize.side_effect = lost_response
        self.post(url, body, status=409)
        view = self.preview_ticket(eid)
        self.assertEqual(view["card_pending"]["reference"], body["request_key"])
        self.post(f"/api/order/{eid}/payment-type", {"method": "cash", "reason": "Other payment",
            "digest": view["digest"], "mark_paid": True}, status=409)
        self.post(url, {**body, "request_key": uuid4().hex}, status=409)
        self.assertTrue(self.post(url, {**body, "token": None, "expiry": None})["marked_paid"])
        self.gateway.authorize.assert_called_once()


class PosCheckoutActivationTests(PosCheckoutFixture):
    def test_default_off_keeps_existing_terminal_checkout_and_website_independent(self):
        state = self.state()
        self.assertFalse(state["enabled"])
        self.assertTrue(state["allow_external"])
        self.assertEqual(state["environment"], "production")
        for scope in ("order", "register", ""):
            self.assertFalse(self.context(scope)["enabled"])
        website_body = {key: value for key, value in self.activation_body().items() if key != "environment"}
        website_body["confirmation"] = "ACTIVATE WEBSITE"
        website = self.owner.put("/api/settings/cardpointe-storefront-activation", json=website_body,
                                 headers={"Origin": self.origin})
        self.assertEqual(website.status_code, 200, website.text)
        self.assertTrue(self.main.cardpointe_storefront_enabled())
        self.assertFalse(self.state()["enabled"])
        self.gateway.reset_mock()
        for kind, body in (("order", self.order()), ("register", self.cart())):
            with self.subTest(kind=kind):
                blocked = self.submit(body, kind=kind)
                self.assertEqual(blocked.status_code, 403, blocked.text)
                external = self.external(body, kind=kind)
                self.assertEqual(external.status_code, 200, external.text)
        self.assertEqual(self.gateway.mock_calls, [])

    def test_owner_opt_in_verifies_saved_credentials_but_enables_only_sale_scopes(self):
        result = self.activate()
        self.gateway_factory.assert_called_once_with(**self.credentials["production"])
        self.assertEqual([call[0] for call in self.gateway.mock_calls], ["test_connection"])
        self.assertTrue(result["merchant_approved"] and result["allow_external"])
        for scope in ("order", "register"):
            context = self.context(scope)
            self.assertTrue(context["enabled"])
            self.assertTrue(context["allow_external"])
            self.assertFalse(context["terminal_enabled"])
        self.assertFalse(self.context("")["enabled"])
        self.assertFalse(self.main.cardpointe_storefront_enabled())
        self.assertFalse(self.main.CARDPOINTE_PRODUCTION_INTERFACES_READY)
        self.assertEqual(self.owner.get("/api/payment-types").json().get("order_card_mode"), "production")
        private_path = self.base.with_name(self.base.name + "-pos-checkout-production")
        self.assertEqual(private_path.stat().st_mode & 0o777, 0o600)
        record = json.loads(private_path.read_text())
        self.assertEqual((record["merchant_id"], record["site"]), ("456", "fts"))
        self.assertIsNotNone(datetime.fromisoformat(record["approved_at"]).tzinfo)
        for secret in (self.credentials["production"]["username"], self.credentials["production"]["password"]):
            self.assertNotIn(secret, json.dumps(self.state()))
            self.assertNotIn(secret, private_path.read_text())
        self.gateway_factory.reset_mock()
        self.disable()
        self.assertTrue(self.state()["merchant_approved"])
        self.assertFalse(self.context()["enabled"])
        self.gateway_factory.assert_not_called()

    def test_activation_requires_owner_https_origin_and_explicit_matching_approval(self):
        seller, _, _ = self.fixture.add_staff("pos-seller", [(1, "sales")])
        for client, headers in ((self.guest, {"Origin": self.origin}),
                                (seller, {"Origin": self.origin}),
                                (self.owner, {}), (self.owner, {"Origin": "https://other.example.test"})):
            with self.subTest(headers=headers, owner=client is self.owner):
                result = self.save(client=client, headers=headers)
                self.assertIn(result.status_code, (303, 403), result.text)
        result = self.owner.put("http://pos.example.test" + self.activation_url, json=self.activation_body(),
                                headers={"Origin": "http://pos.example.test"})
        self.assertEqual(result.status_code, 403, result.text)
        for changes in ({"merchant_approved": False}, {"confirmation": ""}, {"enabled": "true"},
                        {"merchant_id": "789"}, {"site": "other"}, {"extra": "unsupported"},
                        {"environment": "unknown"}):
            with self.subTest(changes=changes):
                result = self.save({**self.activation_body(), **changes})
                self.assertIn(result.status_code, (400, 409), result.text)
        stale_environment = self.save(self.activation_body("uat"))
        self.assertEqual(stale_environment.status_code, 409, stale_environment.text)
        self.assertFalse(self.state()["enabled"])
        self.gateway_factory.assert_not_called()

    def test_failed_connection_and_operator_policy_cannot_enable_staff_charges(self):
        self.gateway.test_connection.side_effect = self.main.cardpointe.GatewayUncertain("Fixture timeout")
        result = self.save()
        self.assertEqual(result.status_code, 502, result.text)
        self.assertFalse(self.state()["enabled"])
        self.gateway.authorize.assert_not_called()
        self.gateway.test_connection.side_effect = None
        for setting, value in (("POS_CARDPOINTE_PRODUCTION_ALLOWED", "0"),
                               ("POS_CARDPOINTE_QUALIFIED_MERCHANT", "789"),
                               ("POS_CARDPOINTE_QUALIFIED_SITE", "other")):
            with self.subTest(setting=setting), patch.dict(os.environ, {setting: value}):
                self.assertFalse(self.state()["activation_available"])
                rejected = self.save()
                self.assertEqual(rejected.status_code, 409, rejected.text)
                self.assertFalse(self.context()["enabled"])
        self.assertEqual(self.gateway.test_connection.call_count, 1)

    def test_choices_are_separate_per_environment_and_bound_to_saved_merchant(self):
        self.activate()
        self.mode("uat")
        self.assertFalse(self.state()["enabled"])
        self.assertEqual(self.state()["environment"], "uat")
        self.assertFalse(self.context(environment="uat")["ledger_enabled"])
        self.activate("uat")
        self.assertTrue(self.context(environment="uat")["ledger_enabled"])
        self.disable("uat")
        self.mode("production")
        self.assertTrue(self.state()["enabled"])
        for change in ({"merchant_id": "789"}, {"site": "other"}):
            with self.subTest(change=change):
                self.main.cardpointe_settings.save(self.base, "production", {**self.credentials["production"], **change})
                self.assertFalse(self.state()["enabled"])
                self.assertFalse(self.context()["enabled"])
        self.main.cardpointe_settings.save(self.base, "production", self.credentials["production"])
        self.assertTrue(self.state()["enabled"])


class PosCheckoutSaleTests(PosCheckoutFixture):
    def test_resumed_order_draft_posts_card_exactly_once(self):
        self.activate()
        key=uuid4().hex
        draft={"fields":{"f-sender":"Fixture Sender"},"items":[{"name":"Counter flowers","qty":1,"price":"10"}],
            "customer_id":None,"tax_exempt":False,"tax_edited":False,"ack_edited":False,"delivery_fee_override":False}
        saved=self.owner.put("/api/order-drafts/"+key,json={"revision":0,"payload":draft})
        self.assertEqual(saved.status_code,200,saved.text)
        body=self.order(request_key=key,order_draft_revision=saved.json()["revision"])
        first=self.submit(body)
        self.assertEqual(first.status_code,200,first.text)
        retry=self.submit(body,token=False)
        self.assertEqual(retry.status_code,200,retry.text)
        self.assertEqual(first.json(),retry.json())
        self.gateway.authorize.assert_called_once()
        self.assertEqual(self.owner.get("/api/order-drafts").json()["rows"],[])
        self.assertEqual(self.owner.get("/api/order-drafts/"+key).status_code,404)

    def test_both_sale_screens_post_exact_fee_tax_and_stock_once(self):
        self.activate()
        self.post("/api/settings", {"credit_card_fee_enabled": "1", "credit_card_fee_rate": "3", "tax_credit_card_fee": "1"})
        seller, _, _ = self.fixture.add_staff("pos-card-cashier", [(1, "sales")])
        self.post("/api/staff/register", {"register_id": 1}, client=seller)
        for kind, body in (("order", self.order(client=seller)), ("register", self.cart(client=seller))):
            with self.subTest(kind=kind):
                first = self.submit(body, kind=kind, client=seller)
                self.assertEqual(first.status_code, 200, first.text)
                replay = self.submit(body, kind=kind, token=False, client=seller)
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertEqual(first.json(), replay.json())
                row = self.attempt(body)
                self.assertEqual(row["status"], "posted")
                self.assertEqual(row["amount_cents"], 1104)
                with closing(self.main.get_db()) as db:
                    payments = db.execute("SELECT id,amount FROM payments WHERE entity_id=?", (first.json()["entity_id"],)).fetchall()
                    self.assertEqual(len(payments), 1)
                    self.assertEqual(Decimal(str(payments[0]["amount"])), Decimal("11.04"))
                    self.assertEqual(row["ledger_key"], f"payments:{payments[0]['id']}")
        self.assertEqual(self.gateway.authorize.call_count, 2)
        for call in self.gateway.authorize.call_args_list:
            self.assertEqual(call.kwargs["cents"], 1104)
            self.assertNotIn("ecommerce", call.kwargs)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='POS-FLOWERS'").fetchone()[0], 18)

    def test_offered_cardpointe_keeps_explicit_external_terminal_recording(self):
        self.activate()
        self.gateway.reset_mock()
        for kind, body in (("order", self.order()), ("register", self.cart())):
            with self.subTest(kind=kind):
                path = "/api/orders" if kind == "order" else "/api/register/checkout"
                unconfirmed = self.owner.post(path, json=body)
                self.assertIn(unconfirmed.status_code, (400, 409), unconfirmed.text)
                result = self.external(body, kind=kind)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertIsNone(self.attempt(body))
        self.assertEqual(self.gateway.mock_calls, [])

    def test_partial_take_order_payment_can_be_recorded_on_external_terminal(self):
        self.activate()
        body = self.order()
        body["payment"]["amount"] = "5.00"
        body["expected_payment_total"] = "5.00"
        integrated = self.submit(body)
        self.assertEqual(integrated.status_code, 409, integrated.text)
        self.assertIsNone(self.attempt(body))
        external = self.external(body)
        self.assertEqual(external.status_code, 200, external.text)
        self.gateway.authorize.assert_not_called()
        with closing(self.main.get_db()) as db:
            paid = db.execute("SELECT amount FROM payments WHERE entity_id=?", (external.json()["entity_id"],)).fetchone()[0]
            self.assertEqual(Decimal(str(paid)), Decimal("5.00"))

    def test_stale_quotes_and_closed_checkbox_never_send_a_new_authorization(self):
        self.activate()
        bodies = {"order": self.order(), "register": self.cart()}
        self.post("/api/settings", {"tax_rate": "10"})
        for kind, body in bodies.items():
            with self.subTest(kind=kind):
                result = self.submit(body, kind=kind)
                self.assertEqual(result.status_code, 409, result.text)
                self.assertIsNone(self.attempt(body))
        self.disable()
        for kind, body in (("order", self.order()), ("register", self.cart())):
            result = self.submit(body, kind=kind)
            self.assertEqual(result.status_code, 403, result.text)
            self.assertIsNone(self.attempt(body))
        self.gateway.authorize.assert_not_called()

    def test_pos_opt_in_does_not_unlock_hardware_or_house_account_payments(self):
        self.activate()
        terminal = self.enterContext(patch.object(self.main.cardpointe_terminal, "Terminal"))
        for kind, body in (("order", self.order()), ("register", self.cart())):
            result = self.submit(body, kind=kind, token=False, suffix="?terminal=1")
            self.assertEqual(result.status_code, 403, result.text)
            self.assertIsNone(self.attempt(body))
        for suffix in ("preflight", "submit", "submit?terminal=1"):
            result = self.owner.post("/api/collections/accounts/1/cardpointe/production/" + suffix,
                                     json={}, headers={"Origin": self.origin})
            self.assertEqual(result.status_code, 403, result.text)
        self.gateway.authorize.assert_not_called()
        terminal.assert_not_called()

    def test_selected_clover_still_owns_new_register_card_sales(self):
        self.activate()
        self.post("/api/settings", {"payment_settings_provider": "clover"})
        body = self.cart()
        clover = self.main.clover_cloud
        with patch.object(clover, "terminal", return_value=None):
            result = self.submit(body, kind="register")
            self.assertIn(result.status_code, (403, 409), result.text)
            self.assertEqual(self.external(body, kind="register").status_code, 409)
        self.gateway.authorize.assert_not_called()
        self.post("/api/settings", {"payment_settings_provider": "external"})
        result = self.external(body, kind="register")
        self.assertEqual(result.status_code, 200, result.text)


class PosCheckoutRecoveryTests(PosCheckoutFixture):
    def timed_out_sale(self, *, kind="order", client=None):
        self.activate()
        body = self.order(client=client) if kind == "order" else self.cart(client=client)
        original = self.gateway.authorize.side_effect

        def timeout(**kwargs):
            original(**kwargs)
            raise self.main.cardpointe.GatewayUncertain("Fixture response was lost")

        self.gateway.authorize.side_effect = timeout
        result = self.submit(body, kind=kind, client=client)
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(self.attempt(body)["status"], "uncertain")
        self.gateway.authorize.assert_called_once()
        return body

    def test_cashier_can_recover_own_saved_register_checkout_after_opt_out(self):
        seller, _, _ = self.fixture.add_staff("recovering-cashier", [(1, "sales")])
        self.post("/api/staff/register", {"register_id": 1}, client=seller)
        body = self.timed_out_sale(kind="register", client=seller)
        self.disable()
        path = "/api/cardpointe/production/recovery/" + body["request_key"]
        draft = seller.get(path + "/draft")
        self.assertEqual(draft.status_code, 200, draft.text)
        self.assertEqual(draft.json()["kind"], "register")
        self.assertEqual(draft.json()["body"]["request_key"], body["request_key"])
        self.assertEqual(self.owner.get(path + "/draft").status_code, 404)
        recovered = seller.post(path, json={}, headers={"Origin": self.origin})
        self.assertEqual(recovered.status_code, 200, recovered.text)
        saved = self.submit(draft.json()["body"], kind="register", token=False, client=seller)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.gateway.authorize.assert_called_once()

    def test_disabled_checkout_recovers_submitted_sale_and_voids_once_without_new_charge(self):
        body = self.timed_out_sale(kind="register")
        self.disable()
        os.environ["POS_CARDPOINTE_PRODUCTION_ALLOWED"] = "0"
        context = self.context("register")
        self.assertFalse(context["enabled"])
        self.assertTrue(context["unresolved"])
        rejected = self.external(body, kind="register")
        self.assertEqual(rejected.status_code, 409, rejected.text)
        injected_token = self.submit(body, kind="register")
        self.assertEqual(injected_token.status_code, 403, injected_token.text)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='POS-FLOWERS'").fetchone()[0], 20)
        path = "/api/cardpointe/production/recovery/" + body["request_key"]
        recovered = self.owner.post(path, json={}, headers={"Origin": self.origin})
        self.assertEqual(recovered.status_code, 200, recovered.text)
        self.assertEqual(recovered.json()["status"], "approved")
        original = self.owner.get(path + "/draft")
        self.assertEqual(original.status_code, 200, original.text)
        saved = self.submit(original.json()["body"], kind="register", token=False)
        self.assertEqual(saved.status_code, 200, saved.text)
        again = self.submit(original.json()["body"], kind="register", token=False)
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual(saved.json(), again.json())
        returned, refund_body = self.refund(saved.json())
        self.assertEqual(returned.status_code, 200, returned.text)
        replay = self.owner.post(f"/api/order/{saved.json()['entity_id']}/refund", json=refund_body,
                                 headers={"Origin": self.origin})
        self.assertEqual(replay.status_code, 200, replay.text)
        self.gateway.authorize.assert_called_once()
        self.gateway.void.assert_called_once()
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='POS-FLOWERS'").fetchone()[0], 19)
            self.assertEqual(db.execute("SELECT count(*) FROM checkout_refunds").fetchone()[0], 1)

    def test_unresolved_payment_blocks_new_reference_and_external_even_after_opt_out(self):
        body = self.timed_out_sale()
        another = self.order()
        result = self.submit(another)
        self.assertEqual(result.status_code, 409, result.text)
        self.disable()
        for attempted in (body, another):
            result = self.external(attempted)
            self.assertEqual(result.status_code, 409, result.text)
        self.gateway.authorize.assert_called_once()

    def test_recovery_rejects_changed_checkout_actor_and_register(self):
        body = self.timed_out_sale()
        self.disable()
        path = "/api/cardpointe/production/recovery/" + body["request_key"]
        seller, _, _ = self.fixture.add_staff("other-pos-cashier", [(1, "sales")])
        self.post("/api/staff/register", {"register_id": 1}, client=seller)
        result = seller.post(path, json={}, headers={"Origin": self.origin})
        self.assertEqual(result.status_code, 404, result.text)
        self.assertEqual(seller.get(path + "/draft").status_code, 404)
        result = self.submit(body, token=False, client=seller)
        self.assertIn(result.status_code, (403, 409), result.text)
        changed = deepcopy(body)
        changed["items"][0]["name"] = "Different flowers"
        result = self.submit(changed, token=False)
        self.assertIn(result.status_code, (403, 409), result.text)
        registers = self.owner.post("/api/admin/registers", json={"name": "Second register", "settings": {}})
        self.assertEqual(registers.status_code, 200, registers.text)
        self.post("/api/staff/register", {"register_id": registers.json()["id"]})
        self.assertEqual(self.owner.get(path + "/draft").status_code, 404)
        result = self.owner.post(path, json={}, headers={"Origin": self.origin})
        self.assertIn(result.status_code, (403, 404, 409), result.text)
        self.gateway.inquire_order.assert_not_called()
        self.gateway.authorize.assert_called_once()

    def test_recovery_keeps_original_designer_after_store_defaults_change(self):
        authorize = self.gateway.authorize.side_effect
        def timeout(**kwargs):
            authorize(**kwargs)
            raise self.main.cardpointe.GatewayUncertain("Fixture response was lost")
        for kind in ("order", "register"):
            with self.subTest(kind=kind):
                self.activate()
                with closing(self.main.get_rw()) as db, db:
                    original, _ = self.main.order_designers.save(db, "Original " + kind)
                    self.main.order_designers.set_default(db, original)
                body = self.order() if kind == "order" else self.cart()
                body.pop("designer", None)
                self.gateway.authorize.side_effect = timeout
                result = self.submit(body, kind=kind)
                self.assertEqual(result.status_code, 409, result.text)
                self.assertEqual(self.attempt(body)["status"], "uncertain")
                self.gateway.authorize.side_effect = authorize
                with closing(self.main.get_rw()) as db, db:
                    replacement, _ = self.main.order_designers.save(db, "Replacement " + kind)
                    self.main.order_designers.set_default(db, replacement)
                self.disable()
                path = "/api/cardpointe/production/recovery/" + body["request_key"]
                recovered = self.owner.post(path, json={}, headers={"Origin": self.origin})
                self.assertEqual(recovered.status_code, 200, recovered.text)
                draft = self.owner.get(path + "/draft")
                self.assertEqual(draft.status_code, 200, draft.text)
                self.assertEqual(draft.json()["body"]["designer"], "Original " + kind)
                saved = self.submit(draft.json()["body"], kind=kind, token=False)
                self.assertEqual(saved.status_code, 200, saved.text)
                with closing(self.main.get_db()) as db:
                    self.assertEqual(db.execute("SELECT designer FROM orders WHERE entity_id=?",
                                                (saved.json()["entity_id"],)).fetchone()[0], "Original " + kind)
        self.assertEqual(self.gateway.authorize.call_count, 2)

    def test_pending_reservation_cannot_charge_after_disabled(self):
        self.activate()
        body = self.order()
        # Simulate interruption after durable reservation but before a sender
        # claims it. A retained draft must never turn into a charge after off.
        def unsent(db, gateway, attempt_id, **kwargs):
            return self.main.gateway_attempts.get(db, attempt_id)
        with patch.object(self.main.cardpointe_execution, "execute", side_effect=unsent):
            reserved = self.submit(body)
        self.assertEqual(reserved.status_code, 409, reserved.text)
        self.assertEqual(self.attempt(body)["status"], "pending")
        self.disable()
        for token in (False, True):
            result = self.submit(body, token=token)
            self.assertIn(result.status_code, (403, 409), result.text)
        self.assertEqual(self.attempt(body)["status"], "pending")
        self.gateway.authorize.assert_not_called()
        self.gateway.inquire_order.assert_not_called()

    def test_enabled_pending_checkout_can_resume_only_its_original_reviewed_sale(self):
        self.activate()
        body = self.order()
        def unsent(db, gateway, attempt_id, **kwargs):
            return self.main.gateway_attempts.get(db, attempt_id)
        with patch.object(self.main.cardpointe_execution, "execute", side_effect=unsent):
            reserved = self.submit(body)
        self.assertEqual(reserved.status_code, 409, reserved.text)
        self.assertEqual(self.attempt(body)["status"], "pending")
        changed = deepcopy(body)
        changed["items"][0]["price"] = "11.00"
        changed["payment"]["amount"] = "11.77"
        changed["expected_total"] = changed["expected_payment_total"] = "11.77"
        rejected = self.submit(changed)
        self.assertIn(rejected.status_code, (403, 409), rejected.text)
        self.gateway.authorize.assert_not_called()
        resumed = self.submit(body)
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertEqual(self.attempt(body)["status"], "posted")
        self.gateway.authorize.assert_called_once()

    def test_changed_original_merchant_or_site_cannot_inquire_or_refund(self):
        body = self.timed_out_sale()
        self.disable()
        path = "/api/cardpointe/production/recovery/" + body["request_key"]
        for change in ({"site": "other"}, {"merchant_id": "789"}):
            with self.subTest(change=change):
                self.main.cardpointe_settings.save(self.base, "production", {**self.credentials["production"], **change})
                result = self.owner.post(path, json={}, headers={"Origin": self.origin})
                self.assertIn(result.status_code, (403, 404, 409), result.text)
                self.assertIn(self.submit(body, token=False).status_code, (403, 409))
        self.gateway.inquire_order.assert_not_called()
        self.gateway.authorize.assert_called_once()

    def test_signed_payment_identity_rejects_tampering_before_recovery(self):
        body = self.timed_out_sale()
        self.disable()
        path = "/api/cardpointe/production/recovery/" + body["request_key"]
        for column, value in (("site", "other"), ("merchant", "789"), ("kind", "register"),
                              ("actor", "999"), ("register_id", 999), ("location_id", 999),
                              ("amount_cents", 999), ("context_hash", "a" * 64),
                              ("signature", "b" * 64)):
            with self.subTest(column=column), closing(self.main.get_rw()) as db:
                previous = db.execute(f"SELECT {column} FROM cardpointe_pos_checkouts WHERE checkout_key=?",
                                      (body["request_key"],)).fetchone()[0]
                db.execute(f"UPDATE cardpointe_pos_checkouts SET {column}=? WHERE checkout_key=?",
                           (value, body["request_key"]))
                db.commit()
                try:
                    result = self.owner.post(path, json={}, headers={"Origin": self.origin})
                    self.assertIn(result.status_code, (403, 404, 409), result.text)
                    self.assertIn(self.submit(body, token=False).status_code, (403, 409))
                finally:
                    db.execute(f"UPDATE cardpointe_pos_checkouts SET {column}=? WHERE checkout_key=?",
                               (previous, body["request_key"]))
                    db.commit()
        self.gateway.inquire_order.assert_not_called()
        self.gateway.authorize.assert_called_once()

    def test_settled_refund_works_after_opt_out_and_encrypted_draft_retention(self):
        self.activate()
        body = self.order()
        result = self.submit(body)
        self.assertEqual(result.status_code, 200, result.text)
        with closing(self.main.get_rw()) as db, db:
            clock = datetime.now(timezone.utc) + timedelta(days=365)
            plan = self.main.gateway_recovery_drafts.retention_plan(db, self.main.SECRET, 90, now=clock)
            self.assertEqual(plan["keys"], [body["request_key"]])
            db.execute("BEGIN IMMEDIATE")
            self.main.gateway_recovery_drafts.retention_apply(db, self.main.SECRET, 90, plan["review_hash"], now=clock)
            self.assertEqual(db.execute("SELECT count(*) FROM gateway_recovery_drafts").fetchone()[0], 0)
        self.disable()
        os.environ["POS_CARDPOINTE_PRODUCTION_ALLOWED"] = "0"
        for transaction in self.transactions.values():
            transaction.update(setlstat="Accepted", voidable="N", refundable="Y")
        returned, refund_body = self.refund(result.json())
        self.assertEqual(returned.status_code, 200, returned.text)
        replay = self.owner.post(f"/api/order/{result.json()['entity_id']}/refund", json=refund_body,
                                 headers={"Origin": self.origin})
        self.assertEqual(replay.status_code, 200, replay.text)
        self.gateway.refund.assert_called_once()
        self.gateway.void.assert_not_called()
        self.gateway.authorize.assert_called_once()
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM checkout_refunds").fetchone()[0], 1)

    def test_backup_retains_payment_identity_and_restore_cannot_replace_existing_evidence(self):
        self.activate()
        body = self.order()
        result = self.submit(body)
        self.assertEqual(result.status_code, 200, result.text)
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path("src/schema_reference.sql").read_text())
        backup = self.owner.get("/api/admin/backup/download?category=records&category=catalog")
        self.assertEqual(backup.status_code, 200, backup.text if backup.status_code != 200 else "")
        with ZipFile(BytesIO(backup.content)) as archive:
            identity = archive.read("data/cardpointe_pos_checkouts.jsonl")
            self.assertIn(body["request_key"].encode(), identity)
            self.assertIn(b'"fts"', identity)
            self.assertNotIn(self.token.encode(), identity)
            for credentials in self.credentials.values():
                self.assertNotIn(credentials["password"].encode(), identity)
        headers = {"Content-Type": "application/zip"}
        preview = self.owner.post("/api/admin/backup/preview", content=backup.content, headers=headers)
        self.assertEqual(preview.status_code, 200, preview.text)
        restore_headers = {**headers, "X-POS-Restore": "replace",
                           "X-POS-Backup-Digest": preview.json()["digest"]}
        path = "/api/admin/backup/restore?category=records&category=catalog"
        rejected = self.owner.post(path, content=backup.content, headers=restore_headers)
        self.assertEqual(rejected.status_code, 409, rejected.text)

        # A replacement database on the same deployment retains the private
        # signing key, merchant credentials and opt-in record outside the backup.
        destination = test_locations.LocationTest("runTest")
        self.addCleanup(destination.doCleanups)
        destination.setUp()
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path("src/schema_reference.sql").read_text())
        restored = destination.owner.post(path, content=backup.content, headers=restore_headers)
        self.assertEqual(restored.status_code, 200, restored.text)
        self.owner = destination.client()
        login = self.owner.post("/login", data={"username": "admin", "password": "owner password long"})
        self.assertEqual(login.status_code, 303, login.text)
        self.post("/api/staff/register", {"register_id": 1})
        self.disable()
        returned, _ = self.refund(result.json())
        self.assertEqual(returned.status_code, 200, returned.text)
        self.gateway.authorize.assert_called_once()
        self.gateway.void.assert_called_once()


class PosCheckoutSandboxTests(PosCheckoutFixture):
    def test_explicit_admin_diagnostics_remain_nonledger_and_do_not_bypass_pos_checkbox(self):
        self.assertEqual(self.main.cardpointe_environment(), "production")
        self.assertFalse(self.state()["enabled"])
        os.environ["POS_CARDPOINTE_UAT_PREVIEW"] = "1"
        self.assertFalse(self.context(environment="uat")["submit_enabled"])
        os.environ["POS_CARDPOINTE_UAT_SUBMIT"] = "1"
        for scope in ("order", "register"):
            context = self.context(scope, environment="uat")
            self.assertTrue(context["submit_enabled"])
            self.assertFalse(context["ledger_enabled"])
            self.assertFalse(context["allow_external"])
            self.assertFalse(context["pos_checkout_enabled"])
            self.assertFalse(context["terminal_enabled"])

        seller, _, _ = self.fixture.add_staff("diagnostic-cashier", [(1, "sales")])
        self.post("/api/staff/register", {"register_id": 1}, client=seller)
        for scope in ("order", "register"):
            denied = seller.get("/api/settings/cardpointe/sandbox?scope=" + scope)
            self.assertEqual(denied.status_code, 403, denied.text)
        denied = self.submit(self.order(client=seller), environment="uat", client=seller)
        self.assertEqual(denied.status_code, 403, denied.text)
        gateway = self.gateways["uat"]
        gateway.authorize.assert_not_called()

        def native_counts():
            with closing(self.main.get_db()) as db:
                return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                             for table in ("orders", "payments", "checkout_requests", "inventory_reservations"))
        before = native_counts()
        body = self.order()
        diagnostic = self.submit(body, environment="uat")
        self.assertEqual(diagnostic.status_code, 200, diagnostic.text)
        self.assertEqual(diagnostic.json()["status"], "approved")
        self.assertTrue(diagnostic.json()["sandbox"])
        self.assertFalse(diagnostic.json()["order_saved"])
        self.assertEqual(diagnostic.json()["amount_cents"], 1070)
        self.assertEqual(native_counts(), before)
        self.assertEqual(self.attempt(body)["status"], "approved")
        self.assertIsNone(self.attempt(body)["ledger_key"])

        # The diagnostic flags never replace the ordinary POS opt-in when the
        # selected checkout environment is Sandbox and orders would be saved.
        self.mode("uat")
        for client in (self.owner, seller):
            for scope in ("order", "register"):
                context = self.context(scope, environment="uat", client=client)
                self.assertFalse(context["submit_enabled"])
                self.assertFalse(context["ledger_enabled"])
            blocked = self.submit(self.order(client=client), environment="uat", client=client)
            self.assertEqual(blocked.status_code, 403, blocked.text)
        self.assertEqual(native_counts(), before)
        gateway.authorize.assert_called_once()

    def test_sandbox_mode_does_not_force_in_store_cards_and_opt_in_is_optional(self):
        self.mode("uat")
        self.assertFalse(self.context(environment="uat")["ledger_enabled"])
        self.assertTrue(self.context("", environment="uat")["ledger_enabled"])
        self.assertTrue(self.main.cardpointe_sandbox_ledger_enabled())
        self.assertTrue(self.main.cardpointe_sandbox_account_enabled())
        for kind, body in (("order", self.order()), ("register", self.cart())):
            with self.subTest(kind=kind):
                blocked = self.submit(body, kind=kind, environment="uat")
                self.assertEqual(blocked.status_code, 403, blocked.text)
                recorded = self.external(body, kind=kind)
                self.assertEqual(recorded.status_code, 200, recorded.text)
        self.activate("uat")
        for kind, body in (("order", self.order()), ("register", self.cart())):
            recorded = self.external(body, kind=kind)
            self.assertEqual(recorded.status_code, 200, recorded.text)
        self.gateways["uat"].authorize.assert_not_called()

    def test_sandbox_payment_refund_and_cleanup_requirement_survive_opt_out(self):
        self.mode("uat")
        self.activate("uat")
        body = self.cart()
        result = self.submit(body, kind="register", environment="uat")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(result.json()["order_saved"])
        order = result.json()["order"]
        self.disable("uat")
        self.assertFalse(self.context("register", environment="uat")["ledger_enabled"])
        refused = self.owner.put("/api/settings/cardpointe-mode", json={"environment": "production"},
                                 headers={"Origin": self.origin})
        self.assertEqual(refused.status_code, 409, refused.text)
        returned, _ = self.refund(order)
        self.assertEqual(returned.status_code, 200, returned.text)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='POS-FLOWERS'").fetchone()[0], 20)
        self.gateways["uat"].authorize.assert_called_once()
        self.gateways["uat"].void.assert_called_once()

    def test_resolved_sandbox_decline_does_not_block_records_restore(self):
        self.mode("uat")
        self.activate("uat")
        gateway = self.gateways["uat"]
        inquire = gateway.inquire.side_effect
        gateway.inquire.side_effect = lambda reference: {
            **inquire(reference), "respstat": "C", "setlstat": "Declined",
        }
        body = self.cart()
        result = self.submit(body, kind="register", environment="uat")
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(self.attempt(body)["status"], "declined")
        self.disable("uat")
        self.mode("production")
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path("src/schema_reference.sql").read_text())
        backup = self.owner.get("/api/admin/backup/download?category=records")
        self.assertEqual(backup.status_code, 200, backup.text if backup.status_code != 200 else "")
        preview = self.owner.post("/api/admin/backup/preview", content=backup.content,
                                  headers={"Content-Type": "application/zip"})
        self.assertEqual(preview.status_code, 200, preview.text)
        restored = self.owner.post("/api/admin/backup/restore?category=records", content=backup.content,
            headers={"Content-Type": "application/zip", "X-POS-Restore": "replace",
                     "X-POS-Backup-Digest": preview.json()["digest"]})
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual(self.attempt(body)["status"], "declined")
        gateway.authorize.assert_called_once()


class CardPointeRegisterTests(PosCheckoutFixture):
    url = "/api/settings/cardpointe/production/register"

    def rows(self, **params):
        res = self.owner.get(self.url, params=params)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.headers["cache-control"], "no-store")
        return res.json()["rows"]

    def test_register_is_admin_only_searchable_and_excludes_sensitive_details(self):
        self.activate()
        seller, _, _ = self.fixture.add_staff("register-cashier", [(1, "sales")])
        self.post("/api/staff/register", {"register_id": 1}, client=seller)
        self.assertEqual(seller.get(self.url).status_code, 403)
        self.assertNotEqual(self.guest.get(self.url).status_code, 200)
        body = self.cart(client=seller)
        quote = self.post("/api/register/cardpointe/production/preflight", body, client=seller)
        self.assertEqual(self.rows()[0]["status"], "quoted")
        sale = self.submit(body, kind="register", client=seller)
        self.assertEqual(sale.status_code, 200, sale.text)
        attempt = self.attempt(body)
        self.gateway.reset_mock()
        amount = f"{quote['amount_cents']/100:.2f}"
        rows = self.rows(employee="REGISTER-CASHIER", reference=body["request_key"], amount=amount)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["channel"], "register")
        self.assertEqual(row["entity_id"], sale.json()["entity_id"])
        self.assertEqual(row["status"], "posted")
        self.assertEqual(row["attempt_id"], attempt["id"])
        for ref in [attempt["retrieval_ref"], attempt["id"], row["order_number"]]:
            self.assertEqual(self.rows(reference=ref), rows)
        for private in (self.token, "context_hash", "merchant", "ciphertext", "password", "signature"):
            self.assertNotIn(private, json.dumps(rows))
        self.assertEqual(self.rows(employee="no-match"), [])
        self.assertEqual(self.rows(amount="93.98"), [])
        self.assertEqual(self.rows(reference="%"), [])
        self.assertEqual(self.gateway.mock_calls, [])
        for params in ({"day":"2026-02-30"}, {"amount":"1.235"}, {"page":0}, {"status":"unsafe"}):
            self.assertEqual(self.owner.get(self.url, params=params).status_code, 400)

    def test_rejected_checkout_is_closed_against_late_authorization(self):
        self.activate()
        body = self.order()
        key = body["request_key"]
        draft = {"fields":{}, "items":[], "customer_id":None, "tax_exempt":False,
                 "tax_edited":False, "ack_edited":False, "delivery_fee_override":False}
        self.owner.put("/api/order-drafts/"+key, json={"revision":0, "payload":draft}).raise_for_status()
        body["order_draft_revision"] = 1
        self.post("/api/orders/cardpointe/production/preflight", body)
        path = "/api/cardpointe/production/recovery/" + key
        self.assertEqual(self.owner.get(path).status_code, 404)
        self.assertEqual(self.rows()[0]["status"], "quoted")
        failed = self.submit({**body, "expected_payment_total":"0.01"})
        self.assertGreaterEqual(failed.status_code, 400)
        self.assertIsNone(self.attempt(body))
        self.assertEqual(self.owner.get(path).json()["status"], "not_sent")
        self.assertEqual(self.rows(status="not_sent")[0]["reference"], key)
        self.assertEqual(self.submit(body).status_code, 409)
        self.gateway.authorize.assert_not_called()
        fresh = self.owner.put("/api/order-drafts/"+key, json={"revision":1, "payload":draft})
        self.assertNotEqual(fresh.json()["draft_id"], key)

    def test_interrupted_payment_and_reversal_remain_searchable_after_recovery(self):
        self.activate()
        body = self.order()
        self.post("/api/orders/cardpointe/production/preflight", body)
        original = self.gateway.authorize.side_effect

        def timeout(**kwargs):
            original(**kwargs)
            raise self.main.cardpointe.GatewayUncertain("Simulated timeout")

        self.gateway.authorize.side_effect = timeout
        self.assertEqual(self.submit(body).status_code, 409)
        row, = self.rows(status="attention")
        self.assertEqual(row["status"], "uncertain")
        self.assertTrue(row["interrupted_at"])
        self.assertEqual(self.rows(status="not_sent"), [])
        verified = self.post("/api/settings/cardpointe/production/review/"+row["id"]+"/inquire", {})
        self.assertEqual(verified["status"], "approved")
        sale = self.submit(body, token=False)
        self.assertEqual(sale.status_code, 200, sale.text)
        self.assertEqual(self.rows(status="interrupted")[0]["status"], "posted")
        self.assertEqual(self.rows(status="attention"), [])
        self.gateway.authorize.assert_called_once()
        returned, refund = self.refund(sale.json())
        self.assertEqual(returned.status_code, 200, returned.text)
        reversal, payment = self.rows(reference=body["request_key"])
        self.assertEqual(reversal["operation"], "void")
        self.assertEqual(reversal["reference"], refund["request_key"])
        self.assertEqual(reversal["attempt_id"], payment["id"])

    def test_shop_day_pagination_declines_and_sandbox_isolation(self):
        with closing(self.main.get_rw()) as db, db:
            for i in range(27):
                stamp = "2026-12-23T04:59:00+00:00"
                db.execute("""INSERT INTO gateway_payment_attempts
                    (id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
                    VALUES (?,?,'cardpointe','123',?,9398,'1',?,'declined',?,?)""",
                    (uuid4().hex,uuid4().hex,"uat" if i==0 else "production","a"*64,stamp,stamp))
        first = self.rows(status="declined",day="2026-12-22",amount="93.98")
        self.assertEqual(len(first), 25)
        last, = self.rows(day="2026-12-22",page=2)
        self.assertNotIn(last, first)
        self.assertEqual(self.rows(day="2026-12-23"), [])

    def test_verified_decline_releases_stock_without_another_authorization(self):
        self.activate()
        body = self.order()
        original = self.gateway.authorize.side_effect

        def timeout(**kwargs):
            result = original(**kwargs)
            self.transactions[result["retref"]].update(respstat="C", setlstat="Declined")
            raise self.main.cardpointe.GatewayUncertain("Simulated timeout")

        self.gateway.authorize.side_effect = timeout
        self.assertEqual(self.submit(body).status_code, 409)
        path = "/api/cardpointe/production/recovery/" + body["request_key"]
        self.assertEqual(self.post(path, {})["status"], "declined")
        self.assertEqual(self.rows(status="declined")[0]["reference"], body["request_key"])
        self.gateway.authorize.assert_called_once()
        with closing(self.main.get_db()) as db:
            hold = db.execute("SELECT state FROM inventory_reservations WHERE request_key=?",
                              ("card:" + body["request_key"],)).fetchone()
            self.assertEqual(hold[0], "released")


    resolution_url = "/api/settings/cardpointe/production/resolve-not-processed"

    def resolution(self, row, **changes):
        return {**{k:row[k] for k in ("checkout_key","attempt_id","status","amount_cents","updated_at")},
                "verified_by":"CardPointe support", "reason":"Interrupted checkout", "confirmed":True, **changes}

    def test_admin_resolution_blocks_replay_retains_evidence_and_allows_a_fresh_payment(self):
        self.activate()
        seller, _, _ = self.fixture.add_staff("sale-review", [(1, "sales")])
        self.post("/api/staff/register", {"register_id":1}, client=seller)
        body = self.order(client=seller)
        key = body["request_key"]
        original = self.gateway.authorize.side_effect
        self.gateway.authorize.side_effect = self.main.cardpointe.GatewayUncertain("lost")
        self.assertEqual(self.submit(body, client=seller).status_code, 409)
        row, = self.rows(status="attention")
        before = self.attempt(body)
        self.assertTrue(row["can_resolve"])
        action = self.resolution(row)
        self.post(self.resolution_url, action, client=seller, status=403)
        self.assertEqual(self.owner.post(self.resolution_url, json=action).status_code, 403)
        for changes in ({"confirmed":False}, {"reason":""}, {"verified_by":None},
                        {"amount_cents":1}, {"attempt_id":None}, {"updated_at":"stale"}, {"token":"invalid"}):
            self.post(self.resolution_url, {**action, **changes}, status=409)
        self.gateway.inquire_order.assert_not_called()
        self.assertEqual(self.context(client=seller)["unresolved"][0]["reference"], key)
        self.assertEqual(self.post(self.resolution_url, action)["status"], "not_processed")
        self.gateway.inquire_order.assert_called_once_with(before["id"])
        self.assertEqual(self.attempt(body), before)
        self.assertEqual(self.context(client=seller)["unresolved"], [])
        self.assertEqual(self.rows(status="attention"), [])
        self.assertEqual(self.owner.get("/api/settings/cardpointe/production/review").json()["attempts"], [])
        resolved, = self.rows(status="not_processed")
        self.assertEqual(resolved["original_status"],"uncertain")
        self.assertFalse(resolved["can_resolve"])
        self.assertEqual(resolved["verified_by"],action["verified_by"])
        path = "/api/cardpointe/production/recovery/"+key
        self.assertEqual(seller.get(path).json()["status"],"not_processed")
        self.assertEqual(seller.get(path+"/draft").status_code,404)
        self.assertEqual(self.owner.get(path).status_code,404)
        self.post(self.resolution_url, action, status=409)
        self.assertGreaterEqual(self.submit(body, client=seller).status_code,400)
        self.assertGreaterEqual(self.submit(body, token=False, client=seller).status_code,400)
        self.gateway.authorize.assert_called_once()
        with closing(self.main.get_db()) as db:
            audit, = db.execute("SELECT * FROM audit_log WHERE tbl='gateway_checkout_resolutions' AND row_id=?", (key,))
            self.assertEqual(audit["actor"],resolved["admin_name"])
            self.assertEqual(audit["at"],resolved["resolved_at"])
            self.assertEqual(json.loads(audit["new"])["reason"],action["reason"])
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?",("card:"+key,)).fetchone()[0],"released")
            self.assertEqual(self.main.cardpointe_pos_unresolved(db, row["actor"]), [])
        self.gateway.authorize.side_effect = original
        fresh = self.submit(self.order(client=seller), client=seller)
        self.assertEqual(fresh.status_code,200,fresh.text)
        self.assertEqual(self.gateway.authorize.call_count,2)

    def test_resolution_refuses_processor_evidence_errors_and_posted_payments(self):
        self.activate()
        body = self.order()
        original = self.gateway.authorize.side_effect

        def timeout(**kwargs):
            original(**kwargs)
            raise self.main.cardpointe.GatewayUncertain("lost")

        self.gateway.authorize.side_effect = timeout
        self.assertEqual(self.submit(body).status_code,409)
        row, = self.rows()
        self.post(self.resolution_url,self.resolution(row),status=409)
        with patch.object(self.gateway, "inquire_order", side_effect=self.main.cardpointe.GatewayUncertain("lost")):
            self.post(self.resolution_url,self.resolution(row),status=409)
        with patch.object(self.gateway, "inquire_order", return_value={"error":"unavailable"}):
            self.post(self.resolution_url,self.resolution(row),status=409)
        self.assertEqual(self.rows(status="not_processed"),[])
        self.post("/api/settings/cardpointe/production/review/"+row["id"]+"/inquire",{})
        approved, = self.rows()
        self.assertEqual(approved["status"],"approved")
        self.post(self.resolution_url,self.resolution(approved),status=409)
        self.assertEqual(self.submit(body,token=False).status_code,200)
        posted, = self.rows()
        self.assertFalse(posted["can_resolve"])
        self.post(self.resolution_url,self.resolution(posted),status=409)
        self.gateway.authorize.assert_called_once()

    def test_legacy_warning_requires_matching_saved_draft_and_rotates_draft_key(self):
        self.activate()
        key = uuid4().hex
        params = dict(reference=key,amount="93.98")
        self.assertIsNone(self.owner.get(self.url,params=params).json()["draft"])
        draft = {"fields":{}, "items":[], "customer_id":None, "tax_exempt":False,
                 "tax_edited":False, "ack_edited":False, "delivery_fee_override":False}
        url = "/api/order-drafts/"+key
        self.owner.put(url, json={"revision":0, "payload":draft}).raise_for_status()
        result = self.owner.get(self.url,params=params).json()
        self.assertEqual(result["rows"],[])
        self.assertEqual(result["draft"]["amount_cents"],9398)
        action = self.resolution(result["draft"])
        self.post(self.resolution_url,{**action,"checkout_key":uuid4().hex},status=409)
        self.post(self.resolution_url,action)
        self.assertEqual(self.owner.get("/api/cardpointe/production/recovery/"+key).json()["status"],"not_processed")
        self.assertEqual(self.rows(**params)[0]["original_status"],"draft")
        saved = self.owner.put(url, json={"revision":1, "payload":draft}).json()
        self.assertNotEqual(saved["draft_id"],key)
        self.assertGreaterEqual(self.submit(self.order(request_key=key,order_draft_revision=1)).status_code,400)
        self.gateway.authorize.assert_not_called()

    def test_pending_resolution_is_atomic_and_prevents_late_claim(self):
        self.activate()
        body = self.order()
        def delay(db, gateway, attempt_id, **kwargs):
            return self.main.gateway_attempts.get(db, attempt_id)
        with patch.object(self.main.cardpointe_execution, "execute", side_effect=delay):
            self.assertEqual(self.submit(body).status_code, 409)
        row, = self.rows()
        self.assertEqual(row["status"], "pending")
        action = self.resolution(row)
        with patch.object(self.main, "audit", side_effect=ValueError("audit unavailable")):
            self.post(self.resolution_url, action, status=409)
        self.assertEqual(self.rows()[0]["status"], "pending")
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?",
                                        ("card:"+row["checkout_key"],)).fetchone()[0], "reserved")
        self.post(self.resolution_url, action)
        with closing(self.main.get_rw()) as db:
            self.assertFalse(self.main.gateway_attempts.claim(db, row["id"]))
        self.gateway.authorize.assert_not_called()

    def test_quote_closure_and_delayed_authorization_are_mutually_exclusive(self):
        self.activate()
        cart = self.cart()
        self.post("/api/register/cardpointe/production/preflight",cart)
        quote, = self.rows()
        with self.main.cardpointe_settings.lock(self.base):
            self.post(self.resolution_url,self.resolution(quote),status=409)
        self.post(self.resolution_url,self.resolution(quote))
        self.assertGreaterEqual(self.submit(cart,kind="register").status_code,400)
        self.assertEqual(self.rows()[0]["status"],"not_processed")
        self.gateway.authorize.assert_not_called()
        cart = self.cart()
        self.post("/api/register/cardpointe/production/preflight",cart)
        quote, = self.rows(status="quoted")
        self.assertEqual(self.submit(cart,kind="register").status_code,200)
        self.post(self.resolution_url,self.resolution(quote),status=409)


if __name__ == "__main__":
    unittest.main()
