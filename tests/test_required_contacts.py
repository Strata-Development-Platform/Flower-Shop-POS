"""Manual checkout contact requirements, with intentional local placeholders."""
from contextlib import closing
import unittest

import test_locations
from app import order_intake


class RequiredContactsTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.body = {"payment_method": "cash", "order_type": "Phone / Delivery", "delivery_charge": "0",
                     "sender_name": "A", "sender_address": "B", "sender_phone": "C",
                     "recipient_name": "D", "shipping_address": "E", "recipient_phone": "F",
                     "items": [{"name": "Roses", "price": "10"}]}

    def post(self, body, status=200):
        # Raw client deliberately bypasses the valid-order fixture helper.
        result = self.owner.post("/api/orders", json=body)
        self.assertEqual(result.status_code, status, result.text)
        return result.json()

    def test_missing_cleared_or_whitespace_fields_cannot_create_order_customer_or_payment(self):
        with closing(self.main.get_db()) as db:
            before = [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                      for table in ("orders", "customers", "payments", "checkout_requests")]
        for key in ("sender_name", "sender_address", "sender_phone", "recipient_name", "shipping_address", "recipient_phone"):
            for value in (None, "", " \t\n", "omitted"):
                body = {**self.body, "new_customer": {"name": "New buyer"}}
                if value == "omitted":
                    del body[key]
                else:
                    body[key] = value
                with self.subTest(key=key, value=value):
                    # A missing sender name can be resolved from a named buyer;
                    # an explicit blank must still be rejected.
                    if key == "sender_name" and value == "omitted":
                        body.pop("new_customer")
                    self.assertIn("Enter the", self.post(body, 400)["error"])
        with closing(self.main.get_db()) as db:
            after = [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("orders", "customers", "payments", "checkout_requests")]
        self.assertEqual(before, after)

    def test_single_character_contacts_are_saved_as_distinct_fields_and_can_be_revalidated(self):
        eid = self.post(self.body)["entity_id"]
        with closing(self.main.get_db()) as db:
            order = dict(db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone())
        contacts = order_intake.checkout_contacts(order)
        self.assertEqual(contacts["sender"], {"name": "A", "address": "B", "phone": "Phone: C"})
        self.assertEqual(contacts["recipient"], {"name": "D", "address": "E", "phone": "Phone: F"})
        same = self.post({**self.body, **dict.fromkeys(("sender_name", "sender_address", "sender_phone", "recipient_name", "shipping_address", "recipient_phone"), "x")})
        with closing(self.main.get_db()) as db:
            order_intake.checkout_contacts(dict(db.execute("SELECT * FROM orders WHERE entity_id=?", (same["entity_id"],)).fetchone()))

    def test_pickup_and_taken_require_sender_but_omit_recipient_requirements(self):
        for mode in ("Taken", "Pickup"):
            body = {k: v for k, v in self.body.items() if not k.startswith("recipient_") and k != "shipping_address"}
            body.update(order_type="Walk-in / " + mode)
            if mode == "Pickup":
                body.update(delivery_date="2026-12-01", pickup_time="14:00", channel_suffix="PU")
            self.post(body)
            self.post({**body, "sender_phone": ""}, 400)

    def test_matching_account_contact_prefills_but_cleared_or_different_sender_is_not_silently_replaced(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO customers(customer_id,name,street,phone) VALUES(90,'Buyer','14 Buyer Lane','8035550100')")
        cid = 90
        body = {k: v for k, v in self.body.items() if not k.startswith("sender_")}
        body["customer_id"] = cid
        self.post(body)
        self.post({**body, "sender_phone": ""}, 400)
        self.post({**body, "sender_name": "Different Sender"}, 400)
        self.post({**body, "sender_name": "Different Sender", "sender_address": "x", "sender_phone": "x"})

    def test_captured_contact_blocks_remain_accepted_for_api_clients(self):
        body = {k: v for k, v in self.body.items() if not k.startswith(("sender_", "recipient_")) and k != "shipping_address"}
        body.update(sender_text="Buyer\n12 Buyer Lane\n8035550100", recipient_lines=["Recipient", "14 Recipient Lane", "8035550101"])
        self.post(body)

    def test_standing_draft_can_be_created_but_incomplete_contacts_block_publishing(self):
        sid = self.pos.post(self.owner, "/api/standing-orders", {"customer_name": "Standing buyer", "description": "Weekly roses", "price": 20,
                            "frequency": "weekly", "next_date": "2026-12-01"})["id"]
        result = self.pos.post(self.owner, f"/api/standing-orders/{sid}/generate", {})
        eid = result["order"]["entity_id"]
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET payment_method='cash' WHERE entity_id=?", (eid,))
        path = f"/api/order/{eid}/draft"
        self.pos.post(self.owner, path, {"is_draft": False}, 400)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET sender_text=?,recipient_text=? WHERE entity_id=?",
                       ("Buyer\nx\nPhone: x", "Recipient\nx\nPhone: x", eid))
        self.pos.post(self.owner, path, {"is_draft": False})
