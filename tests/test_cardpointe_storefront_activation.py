"""Website-only approval and historical payment identity on a disposable POS."""
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import test_locations


class StorefrontActivationFixture(unittest.TestCase):
    activation_url = "/api/settings/cardpointe-storefront-activation"
    settings_url = "/api/settings/cardpointe"
    origin = "https://pos.example.test"

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}))
        for name in (
            "POS_CARDPOINTE_PRODUCTION_ALLOWED",
            "POS_CARDPOINTE_QUALIFIED_MERCHANT",
            "POS_CARDPOINTE_QUALIFIED_SITE",
            "POS_CARDPOINTE_STOREFRONT_STAFF",
            "POS_CARDPOINTE_STOREFRONT_REGISTER",
        ):
            os.environ.pop(name, None)
        fixture = test_locations.LocationTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture, self.main, self.owner = fixture, fixture.main, fixture.owner
        self.guest = fixture.client()
        self.base = Path(self.main.DB).with_name("cardpointe")
        self.approval_path = self.base.with_name(self.base.name + "-storefront-activation")
        self.enterContext(patch.object(self.main, "CARDPOINTE_CONFIG", self.base))
        self.production = {
            "site": "fts", "merchant_id": "456", "username": "website-api",
            "password": "website-fixture-secret",
        }
        self.main.cardpointe_settings.save(self.base, "production", self.production)
        self.gateway = Mock(spec=self.main.cardpointe.CardPointe)
        self.gateway.merchant_id = self.production["merchant_id"]
        self.gateway.base = "https://fts.cardconnect.com/cardconnect/rest/"
        self.gateway.test_connection.return_value = True
        self.gateway_factory = self.enterContext(
            patch.object(self.main.cardpointe, "CardPointe", return_value=self.gateway)
        )
        self.assertEqual(self.main.cardpointe_environment(), "production")
        self.assertFalse(self.main.cardpointe_production_enabled())

    def body(self, **changes):
        return {
            "enabled": True, "merchant_approved": True,
            "merchant_id": self.production["merchant_id"], "site": self.production["site"],
            "confirmation": "ACTIVATE WEBSITE", **changes,
        }

    def save(self, body=None, *, client=None, headers=None):
        return (client or self.owner).put(
            self.activation_url, json=self.body() if body is None else body,
            headers={"Origin": self.origin} if headers is None else headers,
        )

    def activate(self):
        result = self.save()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(self.main.cardpointe_storefront_enabled())
        self.assertFalse(self.main.cardpointe_production_enabled())
        return result

    def disable(self):
        result = self.save(self.body(enabled=False, merchant_approved=False, confirmation=""))
        self.assertEqual(result.status_code, 200, result.text)
        self.assertFalse(self.main.cardpointe_storefront_enabled())
        return result

    def state(self):
        result = self.owner.get(self.settings_url)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["cache-control"], "no-store")
        return result.json()["storefront_activation"]

    def publish_storefront(self):
        os.environ["POS_STOREFRONT_PUBLIC"] = "1"
        with closing(self.main.get_rw()) as db, db:
            db.execute("""INSERT INTO catalog(fn_id,sku,name,price,cost,category)
                VALUES('public-activation-fixture','WEB-FLOWERS','Website flowers',10,2,'Flowers')""")
        draft = {
            "shop": {"name": "Fixture Flowers", "phone": "8045550101",
                     "website_url": "https://shop.example.test"},
            "products": [{"sku": "WEB-FLOWERS", "fn_id": "public-activation-fixture",
                          "availability": "available"}],
        }
        for method, suffix, body in (
            ("PUT", "", {"revision": 0, "draft": draft}),
            ("POST", "/publish", {"revision": 1}),
            ("POST", "/activation", {"revision": 2, "enabled": True}),
        ):
            result = self.owner.request(method, "/api/admin/storefront" + suffix, json=body)
            self.assertEqual(result.status_code, 200, result.text)

    def quote(self):
        tomorrow = (datetime.now(ZoneInfo("America/New_York")).date() + timedelta(days=1)).isoformat()
        body = {
            "location_id": 1,
            "items": [{"product": "website-flowers", "size": -1, "variant": "",
                       "quantity": 1, "unit_cents": 1000}],
            "name": "Website Fixture", "email": "buyer@example.test", "phone": "8045550182",
            "billing_address": "19 Garden Lane, Sample VA 23181",
            "billing_street": "19 Garden Lane", "billing_city": "Sample", "billing_state": "VA",
            "billing_postal": "23181", "billing_country": "US",
            "fulfillment": "pickup", "date": tomorrow, "time": "12:00",
        }
        result = self.guest.post("/checkout/payment/quote", json=body, headers={"Origin": self.origin})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def attempted_website_payment(self, *, status="uncertain"):
        self.activate()
        self.publish_storefront()
        quote = self.quote()
        with closing(self.main.get_rw()) as db:
            session = dict(db.execute("SELECT * FROM storefront_payment_sessions WHERE request_key=?",
                                      (quote["request_key"],)).fetchone())
            body = json.loads(session["checkout"])
            body["designer"] = self.main.order_designers.checkout_name(db, body)
            digest = self.main.gateway_checkout.context_digest(
                body, staff_id=session["actor"], location_id=session["location_id"],
                register_id=session["register_id"], amount_cents=session["amount_cents"],
            )
            attempt = self.main.gateway_attempts.reserve_production(
                db, checkout_key=quote["request_key"], merchant=self.production["merchant_id"],
                amount_cents=session["amount_cents"], actor=str(session["actor"]), context_hash=digest,
            )
            if status != "pending":
                self.main.gateway_attempts.claim(db, attempt["id"])
                if status != "sending":
                    self.main.gateway_attempts.record(db, attempt["id"], status=status,
                        retrieval_ref="123456789012" if status == "approved" else None)
        return quote, session, attempt

    def allowed(self, attempt_id, *, checkout_key=None):
        with closing(self.main.get_db()) as db:
            return self.main.cardpointe_storefront_attempt_allowed(
                db, attempt_id, checkout_key=checkout_key,
            )


class StorefrontActivationApiTests(StorefrontActivationFixture):
    def test_saved_credentials_only_offer_activation_and_do_not_enable_payments(self):
        state = self.state()
        self.assertEqual(set(state), {
            "enabled", "merchant_approved", "activation_available", "merchant_id", "site", "reason",
        })
        self.assertFalse(state["enabled"])
        self.assertFalse(state["merchant_approved"])
        self.assertTrue(state["activation_available"])
        self.assertEqual((state["merchant_id"], state["site"]), ("456", "fts"))
        self.assertTrue(state["reason"])
        self.assertFalse(self.main.cardpointe_storefront_enabled())
        self.assertFalse(self.approval_path.exists())
        self.gateway_factory.assert_not_called()

    def test_owner_activation_rechecks_connection_and_keeps_staff_processing_disabled(self):
        previous = self.owner.post(self.settings_url + "/production/test")
        self.assertEqual(previous.status_code, 200, previous.text)
        self.gateway.reset_mock()
        self.gateway_factory.reset_mock()
        result = self.activate()
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.gateway_factory.assert_called_once_with(**self.production)
        self.assertEqual([call[0] for call in self.gateway.mock_calls], ["test_connection"])
        state = self.state()
        self.assertTrue(state["enabled"] and state["merchant_approved"])
        self.assertEqual(self.approval_path.stat().st_mode & 0o777, 0o600)
        record = json.loads(self.approval_path.read_text())
        self.assertEqual(record["version"], 1)
        self.assertEqual((record["merchant_id"], record["site"]), ("456", "fts"))
        self.assertTrue(record["enabled"] and record["merchant_approved"])
        with closing(self.main.get_db()) as db:
            owner_id = db.execute("SELECT id FROM staff_accounts WHERE username='admin'").fetchone()[0]
        self.assertEqual(record["approved_by"], str(owner_id))
        self.assertIsNotNone(datetime.fromisoformat(record["approved_at"]).tzinfo)
        staff_context = self.owner.get("/api/cardpointe/production/context")
        self.assertEqual(staff_context.status_code, 200, staff_context.text)
        self.assertFalse(staff_context.json()["enabled"])
        self.assertFalse(staff_context.json()["terminal_enabled"])
        self.assertFalse(self.main.CARDPOINTE_PRODUCTION_INTERFACES_READY)
        for private in (self.production["password"], self.production["username"]):
            self.assertNotIn(private, json.dumps(state))
            self.assertNotIn(private, self.approval_path.read_text())

    def test_public_context_opens_and_closes_with_website_approval(self):
        self.publish_storefront()
        path = "/checkout/payment/context"
        before = self.guest.get(path)
        self.assertEqual(before.status_code, 200, before.text)
        self.assertFalse(before.json()["enabled"])
        self.activate()
        enabled = self.guest.get(path).json()
        self.assertTrue(enabled["enabled"])
        self.assertEqual(enabled["site"], "fts")
        self.assertFalse(enabled["sandbox"])
        self.disable()
        self.assertFalse(self.guest.get(path).json()["enabled"])
        self.assertFalse(self.main.cardpointe_production_enabled())

    def test_website_approval_does_not_unlock_staff_checkout_or_terminal_routes(self):
        self.activate()
        self.gateway_factory.reset_mock()
        self.gateway.reset_mock()
        # Disabled staff checkout still accepts original payment references for
        # recovery. Use complete new-sale requests to prove a website approval
        # cannot enter that path or send another authorization.
        order = {"request_key": "website-only-staff-order-001",
                 "items": [{"name": "Counter flowers", "qty": "1", "price": "10"}],
                 "sender_name": "Fixture Sender", "sender_address": "10 Fixture Lane",
                 "sender_phone": "8035550101", "recipient_name": "Fixture Recipient",
                 "shipping_address": "20 Fixture Lane", "recipient_phone": "8035550102",
                 "order_type": "Walk-In / Taken", "delivery_date": "2026-12-15", "delivery_charge": "0",
                 "payment": {"method": "credit_card", "amount": "10.70"},
                 "expected_total": "10.70", "expected_payment_total": "10.70"}
        register = {"request_key": "website-only-staff-register-001", "items": order["items"],
                    "fulfillment": "pickup", "delivery_date": "2026-12-15", "pickup_time": "00:00",
                    "sender": {}, "recipient": {}, "delivery_charge": "0", "method": "credit_card",
                    "payment_amount": "10.70", "expected_total": "10.70", "expected_payment_total": "10.70"}
        token = {"token": "9000000000000000", "expiry": "1230"}
        for path, payload in (
            ("/api/orders/cardpointe/production/preflight", order),
            ("/api/orders/cardpointe/production/submit", {"checkout": order, **token}),
            ("/api/register/cardpointe/production/preflight", register),
            ("/api/register/cardpointe/production/submit", {"checkout": register, **token}),
            ("/api/register/cardpointe/production/submit?terminal=1", {"checkout": register, "token": None, "expiry": None}),
            ("/api/collections/accounts/1/cardpointe/production/preflight", {}),
            ("/api/collections/accounts/1/cardpointe/production/submit", {}),
            ("/api/collections/accounts/1/cardpointe/production/submit?terminal=1", {}),
        ):
            with self.subTest(path=path):
                result = self.owner.post(path, json=payload, headers={"Origin": self.origin})
                self.assertEqual(result.status_code, 403, result.text)
                self.assertIn("error", result.json())
        self.assertEqual(self.gateway.mock_calls, [])

    def test_sandbox_checkout_mode_preserves_saved_approval_and_allows_disable(self):
        self.activate()
        self.gateway_factory.reset_mock()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE cardpointe_environment SET mode='uat'")
        state = self.state()
        self.assertTrue(state["enabled"] and state["merchant_approved"])
        self.assertFalse(self.main.cardpointe_storefront_enabled())
        self.disable()
        self.assertFalse(self.state()["enabled"])
        self.assertTrue(self.state()["merchant_approved"])
        self.gateway_factory.assert_not_called()

    def test_activation_requires_owner_https_and_same_origin(self):
        seller, _, _ = self.fixture.add_staff("website-seller", [(1, "sales")])
        for client, headers in (
            (self.guest, {"Origin": self.origin}),
            (seller, {"Origin": self.origin}),
            (self.owner, {}),
            (self.owner, {"Origin": "https://other.example.test"}),
        ):
            with self.subTest(authenticated=client is not self.guest, headers=headers):
                result = self.save(client=client, headers=headers)
                self.assertIn(result.status_code, (303, 403), result.text)
        insecure = self.owner.put("http://pos.example.test" + self.activation_url,
            json=self.body(), headers={"Origin": "http://pos.example.test"})
        self.assertEqual(insecure.status_code, 403, insecure.text)
        self.gateway_factory.assert_not_called()
        self.assertFalse(self.approval_path.exists())

    def test_activation_rejects_incomplete_approval_stale_identity_and_extra_fields(self):
        missing = self.body()
        del missing["merchant_approved"]
        for body in (
            missing, self.body(merchant_approved=False), self.body(merchant_approved="true"),
            self.body(enabled="true"), self.body(confirmation="ACTIVATE"),
            self.body(merchant_id="789"), self.body(site="other"), self.body(extra="unexpected"),
        ):
            with self.subTest(body=body):
                result = self.save(body)
                self.assertIn(result.status_code, (400, 409), result.text)
                self.assertFalse(self.main.cardpointe_storefront_enabled())
        self.gateway_factory.assert_not_called()
        self.assertFalse(self.approval_path.exists())

    def test_explicit_deployment_restrictions_prevent_new_activation(self):
        for name, value in (
            ("POS_CARDPOINTE_PRODUCTION_ALLOWED", "0"),
            ("POS_CARDPOINTE_PRODUCTION_ALLOWED", ""),
            ("POS_CARDPOINTE_QUALIFIED_MERCHANT", "789"),
            ("POS_CARDPOINTE_QUALIFIED_SITE", "other"),
        ):
            with self.subTest(name=name, value=value), patch.dict(os.environ, {name: value}):
                state = self.state()
                self.assertFalse(state["activation_available"])
                self.assertTrue(state["reason"])
                self.assertIn(self.save().status_code, (400, 409))
                self.assertFalse(self.main.cardpointe_storefront_enabled())
        self.gateway_factory.assert_not_called()
        self.assertFalse(self.approval_path.exists())
        with patch.dict(os.environ, {"POS_CARDPOINTE_PRODUCTION_ALLOWED": "1",
                "POS_CARDPOINTE_QUALIFIED_MERCHANT": "456", "POS_CARDPOINTE_QUALIFIED_SITE": "fts"}):
            self.activate()

    def test_missing_credentials_sandbox_mode_and_uat_identity_cannot_activate_live_website(self):
        self.main.cardpointe_settings.path_for(self.base, "production").unlink()
        self.assertFalse(self.state()["activation_available"])
        self.assertIn(self.save().status_code, (400, 409))
        self.main.cardpointe_settings.save(self.base, "production", self.production)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE cardpointe_environment SET mode='uat'")
        self.assertIn(self.save().status_code, (400, 409))
        self.assertFalse(self.main.cardpointe_storefront_enabled())
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE cardpointe_environment SET mode='production'")
        self.main.cardpointe_settings.save(self.base, "production", {**self.production, "site": "fts-uat"})
        self.assertIn(self.save(self.body(site="fts-uat")).status_code, (400, 409))
        self.assertFalse(self.main.cardpointe_storefront_enabled())
        self.gateway_factory.assert_not_called()
        self.assertFalse(self.approval_path.exists())

    def test_demo_mode_never_opens_website_payments(self):
        with patch.object(self.main, "DEMO_MODE", True):
            self.assertFalse(self.main.cardpointe_storefront_enabled())
            self.assertIn(self.save().status_code, (403, 503))
        self.gateway_factory.assert_not_called()
        self.assertFalse(self.approval_path.exists())

    def test_failed_fresh_connection_does_not_overwrite_historical_approval(self):
        self.activate()
        self.disable()
        retained = self.approval_path.read_bytes()
        self.gateway.reset_mock()
        self.gateway.test_connection.side_effect = self.main.cardpointe.GatewayUncertain("private processor response")
        result = self.save()
        self.assertIn(result.status_code, (409, 502), result.text)
        self.assertFalse(self.main.cardpointe_storefront_enabled())
        self.assertEqual(self.approval_path.read_bytes(), retained)
        self.assertEqual([call[0] for call in self.gateway.mock_calls], ["test_connection"])
        for private in ("private processor response", self.production["password"], self.production["username"]):
            self.assertNotIn(private, result.text)

    def test_disable_retains_approval_without_a_gateway_request(self):
        self.activate()
        before = json.loads(self.approval_path.read_text())
        self.gateway.reset_mock()
        self.gateway_factory.reset_mock()
        self.disable()
        after = json.loads(self.approval_path.read_text())
        self.assertEqual(after, {**before, "enabled": False})
        self.assertTrue(self.state()["merchant_approved"])
        self.gateway_factory.assert_not_called()


class StorefrontAttemptIdentityTests(StorefrontActivationFixture):
    def test_quote_records_production_identity_and_requires_active_approval_to_start(self):
        quote, session, attempt = self.attempted_website_payment(status="pending")
        self.assertEqual((session["gateway_site"], session["gateway_merchant"]), ("fts", "456"))
        self.assertFalse(self.allowed(attempt["id"]))
        with closing(self.main.get_db()) as db:
            self.assertTrue(self.main.cardpointe_storefront_checkout_allowed(db, quote["request_key"],
                actor=str(session["actor"]), amount_cents=session["amount_cents"]))
            self.assertFalse(self.main.cardpointe_storefront_checkout_allowed(db, quote["request_key"],
                actor="999", amount_cents=session["amount_cents"]))
            self.assertFalse(self.main.cardpointe_storefront_checkout_allowed(db, quote["request_key"],
                actor=str(session["actor"]), amount_cents=session["amount_cents"] + 1))
        self.disable()
        with closing(self.main.get_db()) as db:
            self.assertFalse(self.main.cardpointe_storefront_checkout_allowed(db, quote["request_key"]))
        self.assertFalse(self.allowed(attempt["id"]))

    def test_existing_website_payment_remains_serviceable_after_disable_and_runtime_kill_switch(self):
        quote, _, attempt = self.attempted_website_payment()
        self.assertTrue(self.allowed(attempt["id"], checkout_key=quote["request_key"]))
        with patch.object(self.main.time, "time", return_value=quote["expires"] + 1):
            with closing(self.main.get_db()) as db:
                self.assertFalse(self.main.cardpointe_storefront_checkout_allowed(db, quote["request_key"]))
            self.assertTrue(self.allowed(attempt["id"]))
        self.disable()
        with patch.dict(os.environ, {"POS_CARDPOINTE_PRODUCTION_ALLOWED": "0"}):
            self.assertFalse(self.main.cardpointe_storefront_enabled())
            self.assertTrue(self.allowed(attempt["id"], checkout_key=quote["request_key"]))
        self.gateway.authorize.assert_not_called()
        self.gateway.refund.assert_not_called()

    def test_recovery_rejects_wrong_checkout_staff_attempts_and_unsubmitted_or_declined_references(self):
        quote, session, attempt = self.attempted_website_payment(status="pending")
        self.assertFalse(self.allowed(attempt["id"]))
        with closing(self.main.get_rw()) as db:
            self.main.gateway_attempts.claim(db, attempt["id"])
        self.assertTrue(self.allowed(attempt["id"]))
        self.assertFalse(self.allowed(attempt["id"], checkout_key="f" * 32))
        self.assertFalse(self.allowed("missing-attempt"))
        with closing(self.main.get_rw()) as db:
            self.main.gateway_attempts.record(db, attempt["id"], status="declined")
            staff_attempt = self.main.gateway_attempts.reserve_production(db,
                checkout_key="staff-checkout-fixture", merchant="456", amount_cents=session["amount_cents"],
                actor=str(session["actor"]), context_hash="a" * 64)
            self.main.gateway_attempts.claim(db, staff_attempt["id"])
            self.main.gateway_attempts.record(db, staff_attempt["id"], status="uncertain")
        self.assertFalse(self.allowed(attempt["id"], checkout_key=quote["request_key"]))
        self.assertFalse(self.allowed(staff_attempt["id"]))
        self.assertFalse(self.main.cardpointe_production_enabled())

    def test_recovery_rejects_tampered_session_attempt_and_frozen_checkout(self):
        quote, session, attempt = self.attempted_website_payment()
        self.assertTrue(self.allowed(attempt["id"]))
        cases = (
            ("storefront_payment_sessions", "actor", session["actor"] + 1),
            ("storefront_payment_sessions", "amount_cents", session["amount_cents"] + 1),
            ("storefront_payment_sessions", "digest", "a" * 64),
            ("storefront_payment_sessions", "gateway_site", "other"),
            ("storefront_payment_sessions", "gateway_merchant", "789"),
            ("storefront_payment_sessions", "gateway_site", ""),
            ("storefront_payment_sessions", "gateway_merchant", ""),
            ("storefront_payment_sessions", "environment", "uat"),
            ("gateway_payment_attempts", "actor", "999"),
            ("gateway_payment_attempts", "amount_cents", session["amount_cents"] + 1),
            ("gateway_payment_attempts", "context_hash", "b" * 64),
            ("gateway_payment_attempts", "merchant", "789"),
            ("gateway_payment_attempts", "environment", "uat"),
            ("gateway_payment_attempts", "provider", "other"),
        )
        for table, column, value in cases:
            key_column = "request_key" if table == "storefront_payment_sessions" else "id"
            key = quote["request_key"] if table == "storefront_payment_sessions" else attempt["id"]
            with self.subTest(table=table, column=column), closing(self.main.get_rw()) as db:
                previous = db.execute(f"SELECT {column} FROM {table} WHERE {key_column}=?", (key,)).fetchone()[0]
                db.execute(f"UPDATE {table} SET {column}=? WHERE {key_column}=?", (value, key))
                db.commit()
                try:
                    self.assertFalse(self.allowed(attempt["id"]))
                finally:
                    db.execute(f"UPDATE {table} SET {column}=? WHERE {key_column}=?", (previous, key))
                    db.commit()
        changed = json.loads(session["checkout"])
        changed["sender_name"] = "Changed after authorization"
        frozen = json.dumps(changed, sort_keys=True, separators=(",", ":"))
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE storefront_payment_sessions SET checkout=?,digest=? WHERE request_key=?",
                       (frozen, hashlib.sha256(frozen.encode()).hexdigest(), quote["request_key"]))
        self.assertFalse(self.allowed(attempt["id"]))

    def test_recovery_requires_the_original_credentials_and_explicit_qualified_identity(self):
        _, _, attempt = self.attempted_website_payment()
        for field, value in (("merchant_id", "789"), ("site", "other")):
            with self.subTest(field=field):
                self.main.cardpointe_settings.save(self.base, "production", {**self.production, field: value})
                self.assertFalse(self.main.cardpointe_storefront_enabled())
                self.assertFalse(self.allowed(attempt["id"]))
                self.main.cardpointe_settings.save(self.base, "production", self.production)
        for name, value in (("POS_CARDPOINTE_QUALIFIED_MERCHANT", "789"),
                            ("POS_CARDPOINTE_QUALIFIED_SITE", "other")):
            with self.subTest(name=name), patch.dict(os.environ, {name: value}):
                self.assertFalse(self.allowed(attempt["id"]))
        with patch.object(self.main, "DEMO_MODE", True):
            self.assertFalse(self.allowed(attempt["id"]))
        self.assertTrue(self.allowed(attempt["id"]))

    def test_legacy_session_without_gateway_identity_requires_retained_matching_approval(self):
        quote, _, attempt = self.attempted_website_payment()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE storefront_payment_sessions SET gateway_site='',gateway_merchant='' WHERE request_key=?",
                       (quote["request_key"],))
        with closing(self.main.get_db()) as db:
            self.assertFalse(self.main.cardpointe_storefront_checkout_allowed(db, quote["request_key"]))
        self.disable()
        self.assertTrue(self.allowed(attempt["id"]))
        self.approval_path.unlink()
        self.assertFalse(self.allowed(attempt["id"]))

    def test_restore_expiry_marker_blocks_new_charges_but_preserves_existing_payment_recovery(self):
        quote, _, attempt = self.attempted_website_payment(status="approved")
        with closing(self.main.get_rw()) as db, db:
            # Records restore invalidates public quotes with this marker.
            db.execute("UPDATE storefront_payment_sessions SET expires=0 WHERE request_key=?",
                       (quote["request_key"],))
        with closing(self.main.get_db()) as db:
            self.assertFalse(self.main.cardpointe_storefront_checkout_allowed(db, quote["request_key"]))
        self.assertTrue(self.allowed(attempt["id"]))
        self.disable()
        self.assertTrue(self.allowed(attempt["id"]))
        self.gateway.authorize.assert_not_called()

    def test_pre_identity_backup_rows_restore_with_unknown_gateway_identity(self):
        from app import backup_restore
        columns = ["request_key", "secret_hash", "client_hash", "created", "expires", "actor",
                   "location_id", "register_id", "digest", "checkout", "amount_cents", "environment"]
        key = "a" * 32
        checkout = json.dumps({"request_key": key}, sort_keys=True, separators=(",", ":"))
        values = [key, "b" * 64, "c" * 64, 1000, 1900, 1, 1, 1,
                  hashlib.sha256(checkout.encode()).hexdigest(), checkout, 1000, "production"]
        memory = BytesIO()
        with ZipFile(memory, "w") as archive:
            archive.writestr("data/storefront_payment_sessions.jsonl", json.dumps(values) + "\n")
        memory.seek(0)
        with ZipFile(memory) as archive, closing(self.main.get_rw()) as db, db:
            backup_restore.restore_rows(db, archive, "storefront_payment_sessions",
                                        {"columns": columns, "rows": 1}, {1: 1})
            restored = db.execute("SELECT * FROM storefront_payment_sessions WHERE request_key=?", (key,)).fetchone()
            self.assertEqual([restored[column] for column in columns], values)
            self.assertEqual((restored["gateway_site"], restored["gateway_merchant"]), ("", ""))
        self.gateway_factory.assert_not_called()

    def declined_with_stock_hold(self):
        quote, _, attempt = self.attempted_website_payment(status="declined")
        with closing(self.main.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE catalog SET stock_quantity=2,stock_status='in-stock' WHERE sku='WEB-FLOWERS'")
            db.execute("UPDATE gateway_payment_attempts SET retrieval_ref=? WHERE id=?",
                       ("123456789012", attempt["id"]))
            self.main.inventory_reservations.reserve(db, "card:" + quote["request_key"], {"WEB-FLOWERS": 1})
        self.gateway.reset_mock()
        self.gateway_factory.reset_mock()
        return quote, attempt

    def ledger_counts(self):
        with closing(self.main.get_db()) as db:
            return {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
                "orders", "payments", "checkout_requests", "checkout_refunds",
                "gateway_reversals", "gateway_refund_intents",
            )}

    def hold_state(self, quote):
        with closing(self.main.get_db()) as db:
            return db.execute("SELECT state FROM inventory_reservations WHERE request_key=?",
                              ("card:" + quote["request_key"],)).fetchone()[0]

    def test_public_status_releases_a_confirmed_decline_hold_after_interruption_without_gateway_work(self):
        quote, attempt = self.declined_with_stock_hold()
        before = self.ledger_counts()
        self.disable()
        os.environ["POS_CARDPOINTE_PRODUCTION_ALLOWED"] = "0"
        identity = {key: quote[key] for key in ("request_key", "secret")}
        for _ in range(2):
            result = self.guest.post("/checkout/payment/status", json=identity, headers={"Origin": self.origin})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["status"], "declined")
            self.assertEqual(self.hold_state(quote), "released")
        self.assertFalse(self.allowed(attempt["id"]))
        self.assertEqual(self.ledger_counts(), before)
        self.gateway_factory.assert_not_called()
        self.assertEqual(self.gateway.mock_calls, [])

    def test_staff_check_releases_a_confirmed_decline_hold_without_gateway_work(self):
        quote, attempt = self.declined_with_stock_hold()
        before = self.ledger_counts()
        for _ in range(2):
            result = self.owner.post("/api/web-orders/card/" + quote["request_key"], json={"action": "check"})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.json()["status"], "declined")
            self.assertEqual(self.hold_state(quote), "released")
        self.assertFalse(self.allowed(attempt["id"]))
        self.assertEqual(self.ledger_counts(), before)
        self.gateway_factory.assert_not_called()
        self.assertEqual(self.gateway.mock_calls, [])

    def test_confirmed_decline_cleanup_survives_removal_of_credentials_and_approval(self):
        quote, attempt = self.declined_with_stock_hold()
        before = self.ledger_counts()
        self.main.cardpointe_settings.path_for(self.base, "production").unlink()
        self.approval_path.unlink()
        self.assertFalse(self.main.cardpointe_storefront_enabled())
        identity = {key: quote[key] for key in ("request_key", "secret")}
        for entrypoint in ("public_status", "staff_check"):
            with self.subTest(entrypoint=entrypoint):
                # Recreate the interrupted hold so each route must release it independently.
                with closing(self.main.get_rw()) as db, db:
                    db.execute("UPDATE inventory_reservations SET state='reserved' WHERE request_key=?",
                               ("card:" + quote["request_key"],))
                if entrypoint == "public_status":
                    result = self.guest.post("/checkout/payment/status", json=identity,
                                             headers={"Origin": self.origin})
                else:
                    result = self.owner.post("/api/web-orders/card/" + quote["request_key"],
                                             json={"action": "check"})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["status"], "declined")
                self.assertEqual(self.hold_state(quote), "released")
        self.assertFalse(self.allowed(attempt["id"]))
        self.assertEqual(self.ledger_counts(), before)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='WEB-FLOWERS'").fetchone()[0], 2)
        self.gateway_factory.assert_not_called()
        self.assertEqual(self.gateway.mock_calls, [])

    def test_decline_cleanup_preserves_holds_with_wrong_identity_missing_reference_or_changed_checkout(self):
        quote, attempt = self.declined_with_stock_hold()
        before = self.ledger_counts()
        identity = {key: quote[key] for key in ("request_key", "secret")}
        cases = (
            ("storefront_payment_sessions", "gateway_merchant", "789"),
            ("storefront_payment_sessions", "gateway_site", "not/a/site"),
            ("gateway_payment_attempts", "retrieval_ref", None),
            ("gateway_payment_attempts", "context_hash", "b" * 64),
        )
        for table, column, value in cases:
            key_column = "request_key" if table == "storefront_payment_sessions" else "id"
            key = quote["request_key"] if table == "storefront_payment_sessions" else attempt["id"]
            with self.subTest(table=table, column=column), closing(self.main.get_rw()) as db:
                previous = db.execute(f"SELECT {column} FROM {table} WHERE {key_column}=?", (key,)).fetchone()[0]
                db.execute(f"UPDATE {table} SET {column}=? WHERE {key_column}=?", (value, key))
                db.commit()
                try:
                    result = self.guest.post("/checkout/payment/status", json=identity, headers={"Origin": self.origin})
                    self.assertEqual(result.status_code, 200, result.text)
                    self.assertEqual(self.hold_state(quote), "reserved")
                    result = self.owner.post("/api/web-orders/card/" + quote["request_key"], json={"action": "check"})
                    self.assertEqual(result.status_code, 409, result.text)
                    self.assertEqual(self.hold_state(quote), "reserved")
                finally:
                    db.execute(f"UPDATE {table} SET {column}=? WHERE {key_column}=?", (previous, key))
                    db.commit()
        with closing(self.main.get_rw()) as db, db:
            body = json.loads(db.execute("SELECT checkout FROM storefront_payment_sessions WHERE request_key=?",
                                         (quote["request_key"],)).fetchone()[0])
            body["sender_name"] = "Changed after decline"
            frozen = json.dumps(body, sort_keys=True, separators=(",", ":"))
            db.execute("UPDATE storefront_payment_sessions SET checkout=?,digest=? WHERE request_key=?",
                       (frozen, hashlib.sha256(frozen.encode()).hexdigest(), quote["request_key"]))
        self.guest.post("/checkout/payment/status", json=identity, headers={"Origin": self.origin})
        self.owner.post("/api/web-orders/card/" + quote["request_key"], json={"action": "check"})
        self.assertEqual(self.hold_state(quote), "reserved")
        self.assertEqual(self.ledger_counts(), before)
        self.gateway_factory.assert_not_called()
        self.assertEqual(self.gateway.mock_calls, [])


class StorefrontDisabledPaymentLifecycleTests(StorefrontActivationFixture):
    def submit_approved_payment(self):
        self.activate()
        self.publish_storefront()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=2,stock_status='in-stock' WHERE sku='WEB-FLOWERS'")
            designer_id, _ = self.main.order_designers.save(db, "Website original designer")
            self.main.order_designers.set_default(db, designer_id)
        state = {"order_id": None, "cents": None, "settled": False, "voided": False, "refund": None}
        sale_ref, refund_ref = "123456789012", "123456789013"

        def authorize(**kwargs):
            state.update(order_id=kwargs["order_id"], cents=kwargs["cents"])
            return {"merchid": "456", "retref": sale_ref}

        def inquire(reference):
            if reference == refund_ref and state["refund"]:
                return state["refund"]
            self.assertEqual(reference, sale_ref)
            return {
                "merchid": "456", "retref": sale_ref, "orderid": state["order_id"],
                "amount": f"{state['cents'] / 100:.2f}", "respstat": "A",
                "setlstat": "Voided" if state["voided"] else "Accepted" if state["settled"] else "Queued for Capture",
                "voidable": "N" if state["settled"] else "Y",
                "refundable": "Y" if state["settled"] else "N", "avsresp": "Y", "cvvresp": "M",
            }

        def void(reference):
            self.assertEqual(reference, sale_ref)
            state["voided"] = True
            return {"merchid": "456", "retref": sale_ref}

        def refund(reference, cents, *, order_id):
            self.assertEqual(reference, sale_ref)
            state["refund"] = {
                "merchid": "456", "retref": refund_ref, "orderid": order_id,
                "amount": f"{-cents / 100:.2f}", "respstat": "A", "setlstat": "Queued for Capture",
            }
            return {"merchid": "456", "retref": refund_ref}

        self.gateway.authorize.side_effect = authorize
        self.gateway.inquire.side_effect = inquire
        self.gateway.void.side_effect = void
        self.gateway.refund.side_effect = refund
        quote = self.quote()
        payload = {"request_key": quote["request_key"], "secret": quote["secret"],
                   "token": "9000000000000000", "expiry": "1230"}
        result = self.guest.post("/checkout/payment/submit", json=payload, headers={"Origin": self.origin})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["status"], "awaiting_acceptance")
        self.gateway.authorize.assert_called_once()
        self.assertTrue(self.gateway.authorize.call_args.kwargs["ecommerce"])
        self.assertEqual(self.gateway.authorize.call_args.kwargs["billing"]["postal"], "23181")
        with closing(self.main.get_rw()) as db, db:
            frozen = json.loads(db.execute("SELECT checkout FROM storefront_payment_sessions WHERE request_key=?",
                                           (quote["request_key"],)).fetchone()[0])
            self.assertEqual(frozen["designer"], "Website original designer")
            replacement_id, _ = self.main.order_designers.save(db, "Website replacement designer")
            self.main.order_designers.set_default(db, replacement_id)
        self.assert_staff_processing_disabled()
        return quote, state

    def assert_staff_processing_disabled(self):
        self.assertFalse(self.main.cardpointe_production_enabled())
        context = self.owner.get("/api/cardpointe/production/context")
        self.assertEqual(context.status_code, 200, context.text)
        self.assertFalse(context.json()["enabled"])
        self.assertFalse(context.json()["terminal_enabled"])

    def payment_status(self, quote):
        result = self.guest.post("/checkout/payment/status",
            json={key: quote[key] for key in ("request_key", "secret")}, headers={"Origin": self.origin})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def test_authorized_website_order_can_be_accepted_and_refunded_after_disable_once(self):
        quote, state = self.submit_approved_payment()
        self.disable()
        os.environ["POS_CARDPOINTE_PRODUCTION_ALLOWED"] = "0"
        replay = self.guest.post("/checkout/payment/submit", json={
            "request_key": quote["request_key"], "secret": quote["secret"], "token": None, "expiry": None,
        }, headers={"Origin": self.origin})
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["status"], "awaiting_acceptance")
        path = "/api/web-orders/card/" + quote["request_key"]
        accepted = self.owner.post(path, json={"action": "accept"})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(self.owner.post(path, json={"action": "accept"}).json(), accepted.json())
        order_id = accepted.json()["order_id"]
        status = self.payment_status(quote)
        self.assertEqual(status["status"], "posted")
        self.assertEqual(status["confirmation"]["amount_cents"], quote["amount_cents"])
        with closing(self.main.get_db()) as db:
            payments = db.execute("SELECT id,amount FROM payments WHERE entity_id=?", (order_id,)).fetchall()
            self.assertEqual(len(payments), 1)
            payment_id = payments[0]["id"]
            self.assertEqual(self.main.financials.cents(payments[0]["amount"]), quote["amount_cents"])
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='WEB-FLOWERS'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT designer FROM orders WHERE entity_id=?", (order_id,)).fetchone()[0],
                             "Website original designer")
            attempts = db.execute("SELECT status,ledger_key FROM gateway_payment_attempts WHERE checkout_key=?",
                                  (quote["request_key"],)).fetchall()
            self.assertEqual([tuple(row) for row in attempts], [("posted", f"payments:{payment_id}")])
        state["settled"] = True
        refund = {"gateway_refund": True, "request_key": "website-activation-refund-001",
                  "payment_id": payment_id, "cents": quote["amount_cents"], "reason": "Website order returned"}
        for _ in range(2):
            returned = self.owner.post(f"/api/order/{order_id}/refund", json=refund,
                                       headers={"Origin": self.origin})
            self.assertEqual(returned.status_code, 200, returned.text)
        self.gateway.authorize.assert_called_once()
        self.gateway.refund.assert_called_once()
        self.gateway.void.assert_not_called()
        with closing(self.main.get_db()) as db:
            rows = db.execute("SELECT cents FROM checkout_refunds WHERE request_key=?", (refund["request_key"],)).fetchall()
            self.assertEqual([row["cents"] for row in rows], [quote["amount_cents"]])
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (order_id,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM checkout_requests WHERE request_key=?",
                                        (quote["request_key"],)).fetchone()[0], 1)
        self.assert_staff_processing_disabled()
        self.assertFalse(self.main.cardpointe_storefront_enabled())

    def test_unaccepted_website_order_can_be_voided_after_disable_without_a_ticket(self):
        quote, _ = self.submit_approved_payment()
        self.disable()
        path = "/api/web-orders/card/" + quote["request_key"]
        reject = {"action": "reject", "reason": "Flowers unavailable"}
        rejected = self.owner.post(path, json=reject)
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.assertEqual(rejected.json()["status"], "rejected")
        self.assertEqual(rejected.json()["reversal"], "void")
        repeated = self.owner.post(path, json=reject)
        self.assertEqual(repeated.status_code, 200, repeated.text)
        self.assertEqual(repeated.json()["status"], "rejected")
        self.assertEqual(self.payment_status(quote)["status"], "rejected")
        self.gateway.authorize.assert_called_once()
        self.gateway.void.assert_called_once()
        self.gateway.refund.assert_not_called()
        with closing(self.main.get_db()) as db:
            self.assertFalse(db.execute("SELECT 1 FROM checkout_requests WHERE request_key=?",
                                        (quote["request_key"],)).fetchone())
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='WEB-FLOWERS'").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?",
                                        ("card:" + quote["request_key"],)).fetchone()[0], "released")
            reversal = db.execute("""SELECT r.status,r.amount_cents FROM gateway_reversals r
                JOIN gateway_payment_attempts a ON a.id=r.attempt_id WHERE a.checkout_key=?""",
                (quote["request_key"],)).fetchone()
            self.assertEqual(tuple(reversal), ("verified", quote["amount_cents"]))
        self.assert_staff_processing_disabled()
        self.assertFalse(self.main.cardpointe_storefront_enabled())


if __name__ == "__main__":
    unittest.main()
