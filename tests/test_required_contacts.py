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
        self.body = {"payment_method": "cash", "order_type": "Phone / Delivery", "delivery_charge": "0", "delivery_date": "2026-11-20",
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
            eid = self.post(body)["entity_id"]
            if mode == "Pickup":
                html = self.owner.get(f"/print/{eid}/ticket?format=current").text
                address = html.split('class="panel address"', 1)[1].split("</section>", 1)[0]
                self.assertIn("<b>Sender</b><br>A<br>Phone: C", address)
            self.post({**body, "sender_phone": ""}, 400)

    def test_pickup_recipient_is_optional_and_all_supplied_fields_print(self):
        base = {k: v for k, v in self.body.items() if not k.startswith("recipient_") and k != "shipping_address"}
        base.update(order_type="Phone / Pickup", channel_suffix="PU", pickup_time="14:00",
                    sender_name="Pickup Buyer", sender_address="12 Buyer Lane",
                    sender_phone="8035550100", sender_email="buyer@example.test", card_message="Happy birthday")
        for recipient in ({}, {"recipient_name": "Gift Recipient"},
                          {"recipient_phone": "8035550101"},
                          {"recipient_name": "Gift Recipient", "recipient_phone": "8035550101",
                           "shipping_address": "14 Recipient Lane"}):
            eid = self.post({**base, **recipient})["entity_id"]
            detail = self.pos.get(self.owner, f"/api/order/{eid}")
            self.assertIsNone(detail["directions_destination"])
            self.assertEqual(detail["pickup_schedule"], "2026-11-20 · 2:00 PM")
            self.assertEqual(detail["shipping_name"], recipient.get("recipient_name"))
            html = self.owner.get(f"/print/{eid}/ticket?format=current").text
            driver = html.split('class="panel driver"', 1)[1].split("</section>", 1)[0]
            shop = html.split('class="panel store"', 1)[1].split("</section>", 1)[0]
            address = html.split('class="panel address"', 1)[1].split("</section>", 1)[0]
            for panel in (driver, shop):
                self.assertIn("Pickup Buyer", panel)
                self.assertIn("8035550100", panel)
                for value in recipient.values():
                    self.assertIn(value, panel)
            self.assertIn("2026-11-20 · 2:00 PM", address)
            self.assertNotIn("12 Buyer Lane", address)
            self.assertNotIn("buyer@example.test", address)
            if not recipient:
                self.assertNotIn("<h3>Recipient</h3>", driver)
                self.assertIn("<b>Sender</b><br>Pickup Buyer", address)
                self.assertIn("8035550100", address)
                self.assertNotIn("<b>Recipient</b>", address)
            else:
                self.assertIn("<b>Recipient</b>", address)
                self.assertNotIn("Pickup Buyer", address)
                self.assertNotIn("8035550100", address)
            for value in recipient.values():
                self.assertIn(value, address)
            self.assertIn("Pickup signature", driver)
            self.assertNotIn("Delivery signature", driver)
            enclosure = html.split('class="panel enclosure"', 1)[1].split("</section>", 1)[0]
            self.assertIn("Happy birthday", enclosure)
            self.assertNotIn("Pickup Buyer", enclosure)
            self.assertNotIn("8035550100", enclosure)

    def test_delivery_card_prints_sender_name_and_phone_without_sender_address(self):
        eid = self.post({**self.body, "sender_name": "Actual Sender", "sender_phone": "8035550100",
            "sender_address": "12 Private Buyer Lane", "recipient_name": "Delivery Recipient",
            "shipping_address": "14 Recipient Lane", "recipient_phone": "8035550101"})["entity_id"]
        html = self.owner.get(f"/print/{eid}/ticket?format=current").text
        driver = html.split('class="panel driver"', 1)[1].split("</section>", 1)[0]
        for value in ("Actual Sender", "8035550100", "Delivery Recipient", "8035550101", "14 Recipient Lane"):
            self.assertIn(value, driver)
        self.assertNotIn("12 Private Buyer Lane", driver)
        self.assertIn("Delivery signature", driver)
        address = html.split('class="panel address"', 1)[1].split("</section>", 1)[0]
        self.assertNotIn("Actual Sender", address)
        self.assertNotIn("8035550100", address)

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
        result = self.pos.post(self.owner, f"/api/standing-orders/{sid}/generate", {"next_date": "2026-12-01"})
        eid = result["order"]["entity_id"]
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET payment_method='cash' WHERE entity_id=?", (eid,))
        path = f"/api/order/{eid}/draft"
        self.pos.post(self.owner, path, {"is_draft": False}, 400)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET sender_text=?,recipient_text=? WHERE entity_id=?",
                       ("Buyer\nx\nPhone: x", "Recipient\nx\nPhone: x", eid))
        self.pos.post(self.owner, path, {"is_draft": False})

    def test_sender_matches_use_normalized_contacts_aliases_and_no_financial_ledger(self):
        from unittest.mock import patch
        from app import customer_accounts
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO customers(customer_id,name,email,phone,street,zip) VALUES(90,'Jonathan Covington','jon@example.test','(803) 555-0100','12 Buyer Lane','29115')")
            db.execute("INSERT INTO customers(customer_id,name,email) VALUES(91,'Jon Covington','old@example.test')")
            db.execute("INSERT INTO customers(customer_id,name) VALUES(92,'Different Person')")
            customer_accounts.merge(db, 90, 91)
        with patch.object(self.main.financials, 'OrderLedger', side_effect=AssertionError('Contact lookup must not load financials')):
            for query, reason in [({'phone': '+1 803-555-0100'}, 'Same phone'), ({'email': 'OLD@example.test'}, 'Same email'),
                                  ({'name': 'Jonathann Covington'}, 'Similar name'), ({'name': 'Covington Jonathan'}, 'Similar name'),
                                  ({'street': '12 BUYER Lane', 'zip': '29115'}, 'Same address')]:
                found = self.pos.get(self.owner, '/api/customers/matches?' + __import__('urllib.parse', fromlist=['urlencode']).urlencode(query))
                self.assertEqual([row['customer_id'] for row in found['rows']], [90])
                self.assertIn(reason, found['rows'][0]['match_reasons'])
        empty = self.pos.get(self.owner, '/api/customers/matches?name=x&phone=x&street=x')
        self.assertEqual(empty['rows'], [])

    def test_sender_duplicate_review_blocks_all_writes_and_is_rechecked_before_checkout(self):
        from urllib.parse import urlencode
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO customers(customer_id,name,email,street,phone) VALUES(90,'Buyer','buyer@example.test','14 Buyer Lane','8035550100')")
        profile = {'name': 'Buyer', 'email': 'new@example.test', 'phone': '8035550100', 'street': '14 Buyer Lane'}
        body = {**self.body, 'match_sender_customer': True, 'new_customer': profile,
                'request_key': 'sender-checkout-review-001', 'payment': {'method': 'cash', 'amount': '10.70'}}
        def counts():
            with closing(self.main.get_db()) as db:
                return [db.execute('SELECT count(*) FROM ' + table).fetchone()[0] for table in ('orders', 'customers', 'payments', 'checkout_requests')]
        before = counts()
        self.assertIn('Possible customer matches', self.post(body, 409)['error'])
        self.assertEqual(counts(), before)
        review = self.pos.get(self.owner, '/api/customers/matches?' + urlencode(profile))['review_token']
        # A matching customer created during review invalidates the old decision.
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO customers(customer_id,name,phone) VALUES(91,'Other Buyer','8035550100')")
        self.post({**body, 'customer_match_review': review}, 409)
        review = self.pos.get(self.owner, '/api/customers/matches?' + urlencode(profile))['review_token']
        saved = self.post({**body, 'customer_match_review': review})
        self.assertEqual(self.post({**body, 'customer_match_review': review}), saved)
        with closing(self.main.get_db()) as db:
            order = db.execute('SELECT customer_id FROM orders WHERE entity_id=?', (saved['entity_id'],)).fetchone()
            self.assertNotIn(order[0], (90, 91))
            self.assertEqual(db.execute('SELECT phone FROM customers WHERE customer_id=?', (order[0],)).fetchone()[0], '8035550100')
            self.assertEqual(db.execute('SELECT count(*) FROM payments WHERE entity_id=?', (saved['entity_id'],)).fetchone()[0], 1)

    def test_sender_details_create_account_without_second_form_and_selected_account_is_reused(self):
        profile = {'name': 'Unique Sender', 'phone': '8035550199', 'email': 'unique@example.test',
                   'street': '90 Sender Road\nSuite 2', 'city': 'Example', 'state': 'SC', 'zip': '29115', 'company': 'Sender Company'}
        result = self.post({**self.body, 'match_sender_customer': True, 'new_customer': profile,
                            'charge_to_house_account': True, 'payment_method': 'house_account'})
        with closing(self.main.get_db()) as db:
            cid = db.execute('SELECT customer_id FROM orders WHERE entity_id=?', (result['entity_id'],)).fetchone()[0]
            account = dict(db.execute('SELECT * FROM customers WHERE customer_id=?', (cid,)).fetchone())
            self.assertEqual(account['street'], profile['street'])
            self.assertEqual(account['name'], profile['name'])
            total = db.execute('SELECT count(*) FROM customers').fetchone()[0]
        self.post({**self.body, 'match_sender_customer': True, 'customer_id': cid})
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM customers').fetchone()[0], total)

    def test_sender_match_endpoint_respects_order_taking_permissions(self):
        driver, _, _ = self.pos.add_staff('match-driver', [(1, 'driver')])
        sales, _, _ = self.pos.add_staff('match-sales', [(1, 'sales')])
        self.pos.get(driver, '/api/customers/matches?name=Buyer', 403)
        self.pos.get(sales, '/api/customers/matches?name=Buyer')
        self.assertEqual(self.pos.client().get('/api/customers/matches?name=Buyer').status_code, 303)
