"""Web Push subscriptions, session permissions, durable events and encrypted transport."""
from contextlib import closing
import json
import time
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
import requests

import test_fsn_orders
from app import phone_notifications as push, staff


class PhoneNotificationsTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_fsn_orders.FsnOrdersTest("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.pos, self.main, self.owner = self.fixture.pos, self.fixture.main, self.fixture.owner
        public = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.subscription = {"endpoint": "https://fcm.googleapis.com/fcm/send/fixture-browser-token",
                             "keys": {"p256dh": push.b64(public), "auth": push.b64(b"a" * 16)}}
        self.delivered = []

    def subscribe(self, client=None):
        client = client or self.owner
        self.pos.get(client, "/api/phone-notifications")
        return self.pos.post(client, "/api/phone-notifications", {"subscription": self.subscription})

    def rows(self, table):
        with closing(self.main.get_db()) as db:
            return [dict(row) for row in db.execute("SELECT * FROM " + table)]

    def response(self, status=201):
        response = requests.Response()
        response.status_code = status
        response._content = b""
        return response

    def send(self, *args, **kwargs):
        self.delivered.append(json.loads(kwargs["data"]))
        return self.response()

    def order(self, key="phone-order-reference"):
        return self.pos.post(self.owner, "/api/orders", {"request_key": key,
            "payment_method": "cash", "items": [{"name": "Roses", "qty": "1", "price": "25.00"}], "delivery_charge": 0})

    def test_subscription_validation_permissions_and_persistent_keys(self):
        first = self.pos.get(self.owner, "/api/phone-notifications")
        self.assertEqual(set(first), {"public_key", "subscribed"})
        self.assertFalse(first["subscribed"])
        self.subscribe()
        self.assertTrue(self.pos.get(self.owner, "/api/phone-notifications")["subscribed"])
        with closing(self.main.get_rw()) as db, db:
            push.migrate(db)
        self.assertEqual(first["public_key"], self.pos.get(self.owner, "/api/phone-notifications")["public_key"])
        designer, _, _ = self.pos.add_staff("push-designer", [(1, "designer")])
        self.pos.get(designer, "/api/phone-notifications", 403)
        self.pos.post(designer, "/api/phone-notifications", {"subscription": self.subscription}, 403)
        for endpoint in ("http://fcm.googleapis.com/send/x", "https://127.0.0.1/x",
                         "https://fcm.googleapis.com.evil.example/x", "https://fcm.googleapis.com:444/x",
                         "https://user@fcm.googleapis.com/x", "https://web.push.apple.com/x#fragment"):
            self.pos.post(self.owner, "/api/phone-notifications", {"subscription": {**self.subscription, "endpoint": endpoint}}, 400)
        self.pos.post(self.owner, "/api/phone-notifications", {"subscription": {
            **self.subscription, "keys": {"p256dh": "bad", "auth": "bad"}}}, 400)
        self.assertEqual(len(self.rows("phone_push_subscriptions")), 1)

    def test_new_order_is_queued_once_and_sent_without_customer_details(self):
        self.subscribe()
        order = self.order()
        self.assertEqual(self.order(), order)
        self.assertEqual(len(self.rows("phone_push_outbox")), 1)
        # Reloading an already subscribed browser must preserve pending messages.
        self.subscribe()
        self.assertEqual(len(self.rows("phone_push_outbox")), 1)
        with patch.object(push, "webpush", side_effect=self.send):
            push.tick(self.main)
            push.tick(self.main)
        self.assertEqual(len(self.delivered), 1)
        self.assertEqual(self.delivered[0]["url"], f'/pos?notification=order&order_id={order["entity_id"]}')
        self.assertNotIn("Roses", json.dumps(self.delivered))
        self.assertEqual(self.rows("phone_push_outbox"), [])

    def test_fsn_notification_only_on_new_revision_and_acknowledgment_suppresses_pending(self):
        self.subscribe()
        self.fixture.queue = {"4100": test_fsn_orders.incoming("4100")}
        self.fixture.discover()
        self.fixture.discover()
        self.assertEqual(len(self.rows("phone_push_outbox")), 1)
        with patch.object(push, "webpush", side_effect=self.send):
            push.tick(self.main)
            self.fixture.discover()
            push.tick(self.main)
            self.assertEqual(len(self.delivered), 1)
            self.fixture.queue["4100"]["cardMessage"] = "Changed message"
            self.fixture.discover()
            self.assertEqual(len(self.rows("phone_push_outbox")), 1)
            alerts = self.fixture.inbox()["alerts"]
            self.pos.post(self.owner, "/api/fsn/acknowledge", {"environment": "production", "alerts": alerts})
            push.tick(self.main)
        self.assertEqual(len(self.delivered), 1)
        self.assertEqual(self.rows("phone_push_outbox"), [])

    def test_logout_expiry_and_permission_removal_stop_delivery(self):
        for mode in ("permissions", "expiry", "logout"):
            worker, uid, _ = self.pos.add_staff("push-" + mode, [(1, "sales")])
            self.subscribe(worker)
            self.pos.post(worker, "/api/phone-notifications/test", {})
            digest = staff.digest(worker.cookies.get(self.main.COOKIE))
            with closing(self.main.get_rw()) as db, db:
                if mode == "permissions":
                    db.execute("DELETE FROM staff_locations WHERE staff_id=?", (uid,))
                elif mode == "expiry":
                    db.execute("UPDATE staff_sessions SET expires=? WHERE digest=?", (int(time.time()) - 1, digest))
            if mode == "logout":
                self.assertEqual(worker.post("/logout").status_code, 303)
            with patch.object(push, "webpush") as send:
                push.tick(self.main)
                send.assert_not_called()
            self.assertEqual(self.rows("phone_push_outbox"), [])

    def test_cross_location_events_and_old_orders_do_not_notify_new_subscriptions(self):
        order = self.order()
        self.subscribe()
        self.assertEqual(self.rows("phone_push_outbox"), [])
        with closing(self.main.get_rw()) as db, db:
            push.new_order(db, order["entity_id"], 999)
        self.assertEqual(self.rows("phone_push_outbox"), [])
        worker, _, _ = self.pos.add_staff("push-sales", [(1, "sales")])
        self.subscribe(worker)  # Browser switches to a different signed-in account.
        with closing(self.main.get_rw()) as db, db:
            push.new_order(db, order["entity_id"], 999)
        self.assertEqual(self.rows("phone_push_outbox"), [])
        self.pos.post(worker, "/api/phone-notifications/test", {})
        self.assertEqual(worker.delete("/api/phone-notifications").status_code, 200)
        self.assertEqual(self.rows("phone_push_subscriptions"), [])
        self.assertEqual(self.rows("phone_push_outbox"), [])

    def test_transport_retries_failure_and_removes_expired_endpoint(self):
        self.subscribe()
        self.pos.post(self.owner, "/api/phone-notifications/test", {})
        self.pos.post(self.owner, "/api/phone-notifications/test", {}, 429)
        with patch.object(push, "webpush", side_effect=requests.Timeout()):
            push.tick(self.main)
        row = self.rows("phone_push_outbox")[0]
        self.assertEqual(row["attempts"], 1)
        with patch.object(push, "webpush") as send:
            push.tick(self.main)
            send.assert_not_called()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE phone_push_outbox SET retry_at=0")
        with patch.object(push, "webpush", return_value=self.response(410)):
            push.tick(self.main)
        self.assertEqual(self.rows("phone_push_subscriptions"), [])
        self.assertEqual(self.rows("phone_push_outbox"), [])

    def test_real_encryption_signing_and_worker_scope(self):
        self.subscribe()
        self.pos.post(self.owner, "/api/phone-notifications/test", {})
        with patch.object(requests.Session, "post", return_value=self.response()) as transport:
            push.tick(self.main)
        sent = transport.call_args.kwargs
        self.assertIs(sent["allow_redirects"], False)
        self.assertEqual(sent["timeout"], 5)
        self.assertNotIn(b"Phone notifications are working", sent["data"])
        self.assertEqual(sent["headers"]["content-encoding"], "aes128gcm")
        self.assertTrue(sent["headers"]["Authorization"].startswith("vapid "))
        worker = self.pos.client().get("/pos-sw.js")
        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker.headers["service-worker-allowed"], "/")
        self.assertEqual(worker.headers["cache-control"], "no-cache")
