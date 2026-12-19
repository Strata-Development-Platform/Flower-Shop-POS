"""Purchased website details remain private, reviewable, and tied to one sale."""
from contextlib import closing
from datetime import datetime, timedelta
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from PIL import Image

import test_locations
from test_cardpointe_storefront_activation import StorefrontActivationFixture


class WebOrderDetailsTests(StorefrontActivationFixture):
    recipe = "STAFF-ONLY-ARRANGEMENT-RECIPE\nGlass vase\n8 pink roses\n2 stems of greenery"
    addon_recipe = "STAFF-ONLY-BALLOON-RECIPE\nTie with a long ribbon"
    marketing = "Marketing copy describing the wonderful feeling of receiving this arrangement."
    totals = {"subtotal_cents": 9250, "delivery_cents": 1000, "fee_cents": 217,
              "tax_cents": 615, "amount_cents": 11082}

    def setUp(self):
        super().setUp()
        self.activate()
        os.environ["POS_STOREFRONT_PUBLIC"] = "1"
        result = self.owner.post("/api/settings", json={
            "tax_rate": "6", "tax_delivery": True, "delivery_default": "10",
            "delivery_distance_enabled": False, "delivery_zip_enabled": False,
            "credit_card_fee_enabled": True, "credit_card_fee_rate": "2",
            "tax_credit_card_fee": False,
        })
        self.assertEqual(result.status_code, 200, result.text)
        self.photos = [self.upload_photo(color) for color in ("pink", "blue", "brown")]
        with closing(self.main.get_rw()) as db, db:
            db.executemany("""INSERT INTO catalog
                (fn_id,sku,name,price,cost,category,stock_status,stock_quantity,recipe)
                VALUES(?,?,?,?,2,?,'in-stock',?,?)""", [
                ("web-detail-flowers", "WEB-FLOWERS", "Garden vase", 50, "Flowers", 5, self.recipe),
                ("web-detail-balloon", "WEB-BALLOON", "Birthday balloon", 7.50, "Balloons", 10, self.addon_recipe),
                ("web-detail-chocolate", "WEB-CHOCOLATE", "Box of chocolates", 12.50, "Chocolates", 5, ""),
            ])
        products = [
            {"sku": "WEB-FLOWERS", "fn_id": "web-detail-flowers", "title": "Garden vase",
             "availability": "available", "description": self.marketing,
             "photo": self.photos[0], "sizes": [{"name": "Deluxe", "price": "65.00"}]},
            {"sku": "WEB-BALLOON", "fn_id": "web-detail-balloon", "title": "Birthday balloon",
             "availability": "available", "photo": self.photos[1], "checkout_addon": True},
            {"sku": "WEB-CHOCOLATE", "fn_id": "web-detail-chocolate", "title": "Box of chocolates",
             "availability": "available", "photo": self.photos[2], "checkout_addon": True},
        ]
        draft = {"shop": {"name": "Fixture Flowers", "phone": "8045550101",
                          "website_url": "https://shop.example.test"}, "products": products}
        self.storefront_request("PUT", "", {"revision": 0, "draft": draft})
        self.storefront_request("POST", "/publish", {"revision": 1})
        self.storefront_request("POST", "/activation", {"revision": 2, "enabled": True})
        self.gateway_sales = {}

        def authorize(**kwargs):
            reference = str(123456789012 + len(self.gateway_sales))
            self.gateway_sales[reference] = dict(kwargs)
            return {"merchid": "456", "retref": reference}

        def inquire(reference):
            saved = self.gateway_sales[reference]
            return {"merchid": "456", "retref": reference, "orderid": saved["order_id"],
                    "amount": f"{saved['cents'] / 100:.2f}", "respstat": "A",
                    "setlstat": "Queued for Capture", "voidable": "Y", "refundable": "N",
                    "avsresp": "Y", "cvvresp": "M"}

        self.gateway.authorize.side_effect = authorize
        self.gateway.inquire.side_effect = inquire

    def storefront_request(self, method, suffix, body=None):
        result = self.owner.request(method, "/api/admin/storefront" + suffix, json=body)
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def upload_photo(self, color):
        image = BytesIO()
        Image.new("RGB", (8, 8), color).save(image, format="PNG")
        response = self.owner.post("/api/admin/storefront/photos", content=image.getvalue())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["photo"]

    def checkout_payload(self):
        tomorrow = (datetime.now(ZoneInfo("America/New_York")).date() + timedelta(days=1)).isoformat()
        return {"location_id": 1, "items": [
            {"product": "garden-vase", "size": 0, "variant": "Deluxe", "quantity": 1, "unit_cents": 6500},
            {"product": "birthday-balloon", "size": -1, "variant": "", "quantity": 2, "unit_cents": 750},
            {"product": "box-of-chocolates", "size": -1, "variant": "", "quantity": 1, "unit_cents": 1250},
        ], "name": "Website Fixture", "email": "buyer@example.test", "phone": "8045550182",
            "billing_address": "19 Garden Lane, Sample VA 23181", "billing_street": "19 Garden Lane",
            "billing_city": "Sample", "billing_state": "VA", "billing_postal": "23181", "billing_country": "US",
            "fulfillment": "delivery", "date": tomorrow, "recipient": "Fixture Recipient",
            "recipient_phone": "8045550183", "address": "3 Flower Lane, Sample VA 23181",
            "message": "Enjoy your flowers", "instructions": "Leave at reception"}

    def quote(self, payload=None):
        response = self.guest.post("/checkout/payment/quote", json=payload or self.checkout_payload(),
                                   headers={"Origin": self.origin})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def pay(self, quote):
        result = self.guest.post("/checkout/payment/submit", json={
            "request_key": quote["request_key"], "secret": quote["secret"],
            "token": "9000000000000000", "expiry": "1230"}, headers={"Origin": self.origin})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["status"], "awaiting_acceptance")
        return result

    def review(self, quote, client=None):
        response = (client or self.owner).get("/api/web-orders")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("no-store", response.headers["cache-control"])
        return next(row for row in response.json()["rows"] if row["key"] == quote["request_key"])

    def accept(self, quote, client=None):
        response = (client or self.owner).post("/api/web-orders/card/" + quote["request_key"],
                                             json={"action": "accept"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "accepted")
        return response.json()

    def frozen(self, quote):
        with closing(self.main.get_db()) as db:
            row = dict(db.execute("SELECT * FROM storefront_payment_sessions WHERE request_key=?",
                                  (quote["request_key"],)).fetchone())
        return row, json.loads(row["checkout"])

    def ledger(self):
        tables = ("orders", "order_items", "payments", "checkout_requests", "web_order_decisions",
                  "gateway_payment_attempts", "inventory_reservations", "inventory_consumed_items")
        with closing(self.main.get_db()) as db:
            return {name: [tuple(row) for row in db.execute("SELECT * FROM " + name + " ORDER BY rowid")]
                    for name in tables}

    def staff_client(self, username, location, role):
        self.fixture.post(self.owner, "/api/admin/staff", {
            "username": username, "name": username, "password": "staff password long",
            "grants": [{"location_id": location, "grant_name": role}], "must_change_password": True,
        })
        client = self.fixture.client()
        self.fixture.sign_in_temporary(client, username, "staff password long")
        changed = client.post("/password/change", data={"current_password": "staff password long",
            "password": "staff permanent password", "confirmation": "staff permanent password"})
        self.assertEqual(changed.status_code, 303, changed.text)
        self.assertEqual(changed.headers["location"], "/pos")
        return client

    def change_products(self):
        replacement = self.upload_photo("yellow")
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET name='Replacement catalog item',recipe='Replacement recipe',price=99 WHERE sku LIKE 'WEB-%'")
        model = self.storefront_request("GET", "")
        for index, product in enumerate(model["draft"]["products"]):
            product.update(title=f"Replacement item {index}", photo=replacement, checkout_addon=False,
                           sizes=[{"name": "Replacement option", "price": "99.00"}])
        saved = self.storefront_request("PUT", "", {"revision": model["revision"], "draft": model["draft"]})
        self.storefront_request("POST", "/publish", {"revision": saved["revision"]})
        return replacement

    def assert_private_recipe_absent(self, content):
        for marker in ("STAFF-ONLY-ARRANGEMENT-RECIPE", "STAFF-ONLY-BALLOON-RECIPE"):
            self.assertNotIn(marker, content)

    def configure_wire_policy(self):
        response = self.owner.post("/api/settings", json={
            "shop_addr1": "10 Shop Lane", "shop_addr2": "Sample, VA 23181",
            "storefront_wire_enabled": True, "storefront_wire_max_miles": "125",
            "storefront_wire_delivery_fee": "18", "storefront_wire_service_fee": "7",
        })
        self.assertEqual(response.status_code, 200, response.text)
        return {**self.checkout_payload(), "address": "3 Flower Lane\nSample, VA 23181", "recipient_fields": {
            "street": "3 Flower Lane", "city": "Sample", "state": "VA",
            "postal": "23181", "country": "", "unit": "",
        }}

    def test_storefront_wire_policy_quotes_and_posts_remote_orders_without_local_stock_or_auto_send(self):
        from unittest.mock import patch
        from app import fsn

        payload = self.configure_wire_policy()
        routing = self.main.delivery_routing
        expected = {"subtotal_cents": 9250, "delivery_cents": 1800, "wire_fee_cents": 700,
                    "fee_cents": 249, "tax_cents": 705, "amount_cents": 12704}
        with patch.object(self.main, "google_api_key", return_value="route-fixture"), \
                patch.object(routing, "driving_distances", return_value=(201169, 220000)) as routes:
            estimate = self.guest.post("/checkout/estimate", json=payload, headers={"Origin": self.origin})
            self.assertEqual(estimate.status_code, 200, estimate.text)
            self.assertTrue(estimate.json()["wire_out"])
            self.assertEqual({k: estimate.json()[k] for k in expected}, expected)
            quote = self.quote({**payload, "delivery_route_quote": estimate.json()["delivery_route_quote"]})
            routes.assert_called_once()
        self.assertTrue(quote["wire_out"])
        self.assertEqual({k: quote[k] for k in expected}, expected)
        self.pay(quote)
        reviewed = self.review(quote)
        self.assertTrue(reviewed["details"]["storefront_wire_out"])
        self.assertEqual(reviewed["details"]["totals"], expected)
        proof = {k: quote[k] for k in ("request_key", "secret")}
        receipt = self.guest.post("/checkout/payment/receipt", json=proof, headers={"Origin": self.origin})
        self.assertEqual(receipt.status_code, 200, receipt.text)
        self.assertTrue(receipt.json()["wire_out"])
        self.assertEqual(receipt.json()["fulfillment"], "delivery")
        self.assertEqual(receipt.json()["wire_fee_cents"], 700)
        # A changed policy cannot reprice the payment waiting for staff review.
        changed = self.owner.post("/api/settings", json={"storefront_wire_enabled": False,
                                                        "storefront_wire_service_fee": "99"})
        self.assertEqual(changed.status_code, 200, changed.text)
        with patch.object(fsn, "call_fsn") as provider:
            result = self.accept(quote)
            self.assertEqual(self.accept(quote), result)
            provider.assert_not_called()
        eid = result["order_id"]
        with closing(self.main.get_db()) as db:
            order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
            self.assertEqual(order["order_type"], "Website / Wire Out")
            self.assertEqual(self.main.financials.cents(order["delivery_charge"]), 1800)
            self.assertEqual(self.main.financials.cents(order["wire_out_fee"]), 700)
            self.assertEqual(self.main.financials.cents(order["grand_total"]), 12704)
            self.assertEqual(self.main.financials.cents(order["total_paid"]), 12704)
            wire = self.main.wire_out.row_for(db, eid)
            self.assertEqual((wire["state"], wire["environment"], wire["auto_send"], wire["recovery_hold"]),
                             ("ready", "production", 0, 1))
            self.assertTrue(self.main.wire_out.fully_paid(db, eid))
            self.assertEqual(self.main.wire_out.prepare(db, wire)[0]["wire_fee_cents"], 700)
            self.assertFalse(db.execute("SELECT 1 FROM inventory_reservations WHERE request_key=?",
                                        ("card:" + quote["request_key"],)).fetchone())
            self.assertEqual(dict(db.execute("SELECT sku,stock_quantity FROM catalog WHERE sku LIKE 'WEB-%'")),
                             {"WEB-FLOWERS": 5, "WEB-BALLOON": 10, "WEB-CHOCOLATE": 5})
        self.gateway.authorize.assert_called_once()

    def test_storefront_policy_boundary_is_independent_of_pos_cutoff_and_pickup(self):
        from unittest.mock import patch

        payload = self.configure_wire_policy()
        routing = self.main.delivery_routing
        with patch.object(self.main, "google_api_key", return_value="route-fixture"), \
                patch.object(routing, "driving_distances", return_value=(201168, 220000)) as routes:
            quote = self.quote(payload)
            routes.assert_called_once()
        self.assertFalse(quote.get("wire_out", False))
        self.assertNotIn("wire_fee_cents", quote)
        self.assertEqual(quote["delivery_cents"], 1000)
        self.pay(quote)
        eid = self.accept(quote)["order_id"]
        with closing(self.main.get_db()) as db:
            self.assertIsNone(self.main.wire_out.row_for(db, eid))
        pickup = {**payload, "fulfillment": "pickup", "time": "10:00"}
        with patch.object(routing, "driving_distances") as routes:
            pickup_quote = self.quote(pickup)
            routes.assert_not_called()
        self.assertEqual(pickup_quote["delivery_cents"], 0)
        self.assertFalse(pickup_quote.get("wire_out", False))
        with closing(self.main.get_db()) as db:
            settings = self.main.read_settings(db, location=1)
            self.assertEqual(routing.preferences(settings)["delivery_cutoff_miles"], routing.order_pricing.amount("25", "cutoff"))
        denied = self.owner.post("/api/orders", json={
            "items": [{"name": "Forged website order", "qty": 1, "price": "10"}],
            "payment_method": "cash", "order_type": "Website / Wire Out",
            "storefront_delivery_policy": {"wire_out": True}, "delivery_charge": "0",
        })
        self.assertEqual(denied.status_code, 400, denied.text)

    def test_review_freezes_products_addons_and_totals_before_single_acceptance(self):
        quote = self.quote()
        self.assertEqual({key: quote[key] for key in self.totals}, self.totals)
        self.pay(quote)
        original_row, original_body = self.frozen(quote)
        self.assertEqual(original_body["web_order_totals"], self.totals)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 1)
            self.assertFalse(db.execute("SELECT 1 FROM checkout_requests WHERE request_key=?",
                                        (quote["request_key"],)).fetchone())
        self.change_products()
        before = self.ledger()
        pending = self.review(quote)
        self.assertEqual(self.review(quote), pending)
        self.assertEqual(self.ledger(), before)
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["decision"])
        self.assertEqual(pending["details"]["totals"], self.totals)
        lines = pending["details"]["items"]
        self.assertEqual([(line["name"], line["variant"], line["qty"], line["price"], line["is_addon"],
                           line["line_total_cents"]) for line in lines], [
            ("Garden vase", "Deluxe", 1, "65.00", False, 6500),
            ("Birthday balloon", "", 2, "7.50", True, 1500),
            ("Box of chocolates", "", 1, "12.50", True, 1250),
        ])
        self.assertEqual([line["recipe"] for line in lines], [self.recipe, self.addon_recipe, ""])
        self.assertTrue(all(line["photo_url"] for line in lines))
        self.assertNotIn(self.marketing, json.dumps(lines))
        accepted = self.accept(quote)
        self.assertEqual(self.accept(quote), accepted)
        order_id = accepted["order_id"]
        ticket = self.owner.get(f"/api/order/{order_id}")
        self.assertEqual(ticket.status_code, 200, ticket.text)
        self.assertEqual([(line["name"], line["variant"] or "", line["qty"], line["recipe"])
                          for line in ticket.json()["items"]], [
            ("Garden vase", "Deluxe", 1, self.recipe),
            ("Birthday balloon", "", 2, self.addon_recipe),
            ("Box of chocolates", "", 1, ""),
        ])
        self.assertEqual(self.frozen(quote), (original_row, original_body))
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (order_id,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM checkout_requests WHERE request_key=?",
                                        (quote["request_key"],)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM web_order_decisions WHERE source='card' AND request_key=?",
                                        (quote["request_key"],)).fetchone()[0], 1)
            self.assertEqual(dict(db.execute("SELECT sku,stock_quantity FROM catalog WHERE sku LIKE 'WEB-%'")),
                             {"WEB-FLOWERS": 4, "WEB-BALLOON": 8, "WEB-CHOCOLATE": 4})
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?",
                                        ("card:" + quote["request_key"],)).fetchone()[0], "consumed")
        self.gateway.authorize.assert_called_once()
        self.gateway.refund.assert_not_called()
        self.gateway.void.assert_not_called()

    def test_client_metadata_is_ignored_and_private_recipes_stay_out_of_public_responses(self):
        row = self.owner.get("/api/catalog?page=1&q=WEB-FLOWERS").json()["rows"][0]
        product = {"sku": row["sku"], "name": row["name"], "price": "50", "cost": "2",
                   "category": "Flowers", "original_sku": row["sku"], "original_fn_id": row["fn_id"]}
        for update in ({**product, "recipe": self.recipe}, product):
            response = self.owner.put(f'/api/catalog/products/{row["id"]}', json=update)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["product"]["recipe"], self.recipe)
        model = self.storefront_request("GET", "")
        self.assertEqual(next(item for item in model["catalog"] if item["sku"] == "WEB-FLOWERS")["recipe"],
                         self.recipe)
        raw = self.checkout_payload()
        for item in raw["items"]:
            item.update(name="FORGED-NAME", recipe="FORGED-RECIPE", photo="f" * 32 + ".png",
                        photo_url="https://example.invalid/forged.png", is_addon=False, product_slug="forged")
        raw.update(web_order_totals={"amount_cents": 1}, recipe="FORGED-RECIPE")
        quote = self.quote(raw)
        self.assertEqual({key: quote[key] for key in self.totals}, self.totals)
        _, saved = self.frozen(quote)
        self.assertEqual([line["recipe"] for line in saved["items"]], [self.recipe, self.addon_recipe, ""])
        self.assertEqual([line["is_addon"] for line in saved["items"]], [False, True, True])
        self.assertNotIn("FORGED", json.dumps(saved))
        for path in ("/storefront.json", "/products/garden-vase/", "/checkout/"):
            response = self.guest.get(path)
            self.assertEqual(response.status_code, 200, response.text)
            self.assert_private_recipe_absent(response.text)
        estimate = self.guest.post("/checkout/estimate", json=raw, headers={"Origin": self.origin})
        self.assertEqual(estimate.status_code, 200, estimate.text)
        self.assert_private_recipe_absent(estimate.text + json.dumps(quote))
        self.assert_private_recipe_absent(self.pay(quote).text)
        accepted = self.accept(quote)
        status = self.guest.post("/checkout/payment/status", json={key: quote[key] for key in ("request_key", "secret")},
                                 headers={"Origin": self.origin})
        self.assertEqual(status.status_code, 200, status.text)
        self.assertEqual(status.json()["status"], "posted")
        self.assert_private_recipe_absent(status.text)
        order_id = accepted["order_id"]
        for view in ("invoice", "receipt"):
            response = self.owner.get(f"/print/{order_id}/{view}")
            self.assertEqual(response.status_code, 200, response.text)
            self.assert_private_recipe_absent(response.text)
            self.assertNotIn(self.marketing, response.text)
        ticket = self.owner.get(f"/print/{order_id}/ticket?format=current")
        self.assertEqual(ticket.status_code, 200, ticket.text)
        self.assertIn("STAFF-ONLY-ARRANGEMENT-RECIPE", ticket.text)
        self.assertNotIn(self.marketing, ticket.text)

    def test_customer_receipt_is_private_frozen_and_emails_only_original_buyer(self):
        from unittest.mock import patch
        from app import storefront_visitors

        from app import order_intake, storefront_orders

        page = self.guest.get("/checkout/")
        self.assertEqual(page.status_code, 200)
        self.assertIn('name="occasion"', page.text)
        for name in order_intake.OCCASION_CHOICES:
            self.assertIn(name.replace("'", "&#x27;"), page.text)
        with self.assertRaisesRegex(ValueError, "Choose an occasion"):
            storefront_orders.contacts({**self.checkout_payload(), "occasion": "invalid occasion"})
        self.assertEqual(storefront_orders.contacts(self.checkout_payload())["occasion"], "")
        quote = self.quote({**self.checkout_payload(), "occasion": "Birthday"})
        proof = {key: quote[key] for key in ("request_key", "secret")}
        def receipt(path="receipt", body=None, origin=None):
            return self.guest.post("/checkout/payment/" + path,
                                   json=proof if body is None else body,
                                   headers={"Origin": origin or self.origin})

        self.assertEqual(receipt().status_code, 404)
        self.pay(quote)
        self.change_products()
        before = self.ledger()
        self.assertEqual(receipt(body={**proof, "secret": "wrong"}).status_code, 404)
        self.assertEqual(receipt(origin="https://untrusted.example").status_code, 403)
        result = receipt()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("no-store", result.headers["cache-control"])
        details = result.json()
        self.assertEqual(details["status"], "awaiting_acceptance")
        self.assertEqual(details["card_label"], "Card ending 0000")
        self.assertNotIn("expiry", details)
        self.assertNotIn("12/2030", result.text)
        self.assertIsNone(details["order_number"])
        self.assertEqual(details["reference"], quote["request_key"][:12].upper())
        self.assertEqual(details["email"], "buyer@example.test")
        self.assertEqual(details["recipient"], "Fixture Recipient")
        self.assertEqual(details["message"], "Enjoy your flowers")
        self.assertEqual(details["occasion"], "Birthday")
        self.assertEqual(self.review(quote)["details"]["occasion"], "Birthday")
        self.assertEqual({key: details[key] for key in self.totals}, self.totals)
        self.assertEqual([(item["name"], item["variant"], item["quantity"], item["total_cents"])
                          for item in details["items"]], [
            ("Garden vase", "Deluxe", 1, 6500),
            ("Birthday balloon", "", 2, 1500),
            ("Box of chocolates", "", 1, 1250),
        ])
        self.assert_private_recipe_absent(result.text)
        self.assertNotIn(quote["secret"], result.text)
        self.assertNotIn("9000000000000000", result.text)
        self.assertNotIn("gateway_billing", result.text)
        with patch.object(storefront_visitors, "send") as send:
            self.assertEqual(receipt("receipt-email", {**proof, "email": "other@example.test"}).status_code, 400)
            send.assert_not_called()
            mailed = receipt("receipt-email")
            self.assertEqual(mailed.status_code, 200, mailed.text)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1], "buyer@example.test")
            self.assertIn("$110.82", send.call_args.args[3])
            self.assertIn("Garden vase", send.call_args.args[3])
            self.assertIn("Occasion: Birthday", send.call_args.args[3])
            self.assertIn("Card ending 0000", send.call_args.args[3])
            self.assertNotIn("12/2030", send.call_args.args[3])
            self.assert_private_recipe_absent(send.call_args.args[3])
            self.assertEqual(receipt("receipt-email").status_code, 429)
            send.assert_called_once()
        self.assertEqual(before, self.ledger())
        self.accept(quote)
        posted = receipt()
        self.assertEqual(posted.status_code, 200, posted.text)
        self.assertEqual(posted.json()["status"], "posted")
        self.assertTrue(posted.json()["order_number"])
        self.assertEqual(posted.json()["occasion"], "Birthday")
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT occasion FROM orders WHERE increment_id=?",
                                       (posted.json()["order_number"],)).fetchone()[0], "Birthday")
        self.gateway.authorize.assert_called_once()

    def test_review_uses_paid_totals_after_shop_pricing_changes(self):
        quote = self.quote()
        self.pay(quote)
        response = self.owner.post("/api/settings", json={"tax_rate": "9", "delivery_default": "35",
                                                        "credit_card_fee_rate": "3"})
        self.assertEqual(response.status_code, 200, response.text)
        before = self.ledger()
        self.assertEqual(self.review(quote)["details"]["totals"], self.totals)
        self.assertEqual(self.ledger(), before)
        self.gateway.authorize.assert_called_once()

    def test_legacy_paid_checkout_without_metadata_remains_reviewable(self):
        quote = self.quote()
        _, body = self.frozen(quote)
        body.pop("web_order_totals")
        for item in body["items"]:
            for field in ("recipe", "photo", "is_addon", "product_slug"):
                item.pop(field, None)
        old_checkout = json.dumps(body, sort_keys=True, separators=(",", ":"))
        with closing(self.main.get_rw()) as db, db:
            db.execute("DELETE FROM web_order_product_photos")
            db.execute("UPDATE storefront_payment_sessions SET checkout=?,digest=? WHERE request_key=?",
                       (old_checkout, hashlib.sha256(old_checkout.encode()).hexdigest(), quote["request_key"]))
        self.pay(quote)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET recipe='Later catalog recipe' WHERE sku LIKE 'WEB-%'")
        before = self.ledger()
        review = self.review(quote)
        self.assertEqual(self.ledger(), before)
        self.assertEqual(review["details"]["totals"], {
            "subtotal_cents": 9250, "delivery_cents": 1000, "fee_cents": None,
            "tax_cents": None, "amount_cents": 11082,
        })
        for item in review["details"]["items"]:
            self.assertEqual(item["recipe"], "")
            self.assertFalse(item["photo_url"])
            self.assertFalse(item["is_addon"])
        accepted = self.accept(quote)
        self.assertEqual(self.accept(quote), accepted)
        response = self.owner.get(f'/api/order/{accepted["order_id"]}')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([item["recipe"] for item in response.json()["items"]], ["", "", ""])
        self.assertEqual([item["variant"] or "" for item in response.json()["items"]], ["Deluxe", "", ""])
        self.assertNotIn("Later catalog recipe", response.text)
        self.gateway.authorize.assert_called_once()

    def test_saved_photos_survive_website_cleanup_and_remain_scoped_to_staff(self):
        quote = self.quote()
        unused = self.owner.get(f'/api/web-orders/card/{quote["request_key"]}/items/0/photo')
        self.assertEqual(unused.status_code, 404, unused.text)
        self.pay(quote)
        reviewer = self.staff_client("web-reviewer", 1, "sales")
        other = self.staff_client("web-other-store", self.fixture.branch, "sales")
        driver = self.staff_client("web-driver", 1, "driver")
        pending = self.review(quote, reviewer)
        urls = [item["photo_url"] for item in pending["details"]["items"]]
        originals = []
        for url in urls:
            response = reviewer.get(url)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.headers["content-type"].startswith("image/"))
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            self.assertIn("private", response.headers["cache-control"])
            originals.append(response.content)
            for forbidden in (self.guest, other, driver):
                denied = forbidden.get(url)
                if forbidden is self.guest:
                    self.assertEqual(denied.status_code, 303, denied.text)
                    self.assertTrue(denied.headers["location"].startswith("/login"))
                else:
                    self.assertIn(denied.status_code, (403, 404), denied.text)
                self.assertNotEqual(denied.content, response.content)
        self.assertEqual(other.get("/api/web-orders").json()["rows"], [])
        self.assertEqual(self.owner.get(f'/api/web-orders/card/{quote["request_key"]}/items/99/photo').status_code, 404)
        self.assertEqual(self.owner.get('/api/web-orders/card/' + '0' * 32 + '/items/0/photo').status_code, 404)
        self.change_products()
        with closing(self.main.get_rw()) as db, db:
            db.executemany("UPDATE storefront_photos SET created_at='2000-01-01' WHERE name=?",
                           [(name,) for name in self.photos])
        self.upload_photo("green")
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM storefront_photos WHERE name IN (?,?,?)",
                                        self.photos).fetchone()[0], 0)
        self.assertEqual([reviewer.get(url).content for url in urls], originals)
        for photo in self.photos:
            self.assertEqual(self.guest.get("/assets/" + photo).status_code, 404)
        accepted = self.accept(quote, reviewer)
        history = self.review(quote, reviewer)
        self.assertEqual(history["decision"]["order_id"], accepted["order_id"])
        self.assertEqual([item["photo_url"] for item in history["details"]["items"]], urls)
        self.assertEqual([reviewer.get(url).content for url in urls], originals)
        self.gateway.authorize.assert_called_once()

    def test_records_backup_restores_recipes_and_photos_without_website_reference_content(self):
        from app import backup_restore
        quote = self.quote()
        self.pay(quote)
        accepted = self.accept(quote)
        photo_url = self.review(quote)["details"]["items"][0]["photo_url"]
        original_photo = self.owner.get(photo_url)
        self.assertEqual(original_photo.status_code, 200, original_photo.text)
        root = Path(self.main.DB).parent
        archive_path = root / "web-order-records.zip"
        with closing(self.main.get_rw()) as db, db:
            db.executescript(Path("src/schema_reference.sql").read_text())
        with closing(self.main.get_db()) as db:
            backup_restore.create(db, archive_path, ["records"], root, root, root, root / "missing.css")
        with ZipFile(archive_path) as archive:
            manifest = backup_restore.read_manifest(archive)
            tables = manifest["categories"]["records"]["tables"]
            self.assertIn("web_order_product_photos", tables)
            self.assertNotIn("storefront", tables)
            self.assertNotIn("storefront_photos", tables)
            self.assertEqual(tables["web_order_product_photos"]["rows"], 3)
            target = test_locations.LocationTest("runTest")
            self.addCleanup(target.doCleanups)
            target.setUp()
            with closing(target.main.get_rw()) as db, db:
                db.executescript(Path("src/schema_reference.sql").read_text())
                backup_restore.restore(db, archive, manifest, ["records"], target.main.audit, "Fixture restore")
            login = target.owner.post("/login", data={"username": "admin", "password": "owner password long"})
            self.assertEqual(login.status_code, 303, login.text)
            restored = target.owner.get(photo_url)
            self.assertEqual(restored.status_code, 200, restored.text)
            self.assertEqual(restored.content, original_photo.content)
            order = target.owner.get(f'/api/order/{accepted["order_id"]}')
            self.assertEqual(order.status_code, 200, order.text)
            self.assertEqual(order.json()["items"][0]["recipe"], self.recipe)
            self.assertEqual(order.json()["card_labels"], ["Card ending 0000"])
            self.assertNotIn("12/2030", order.text)
            audit = target.owner.get(f'/api/order/{accepted["order_id"]}/audit')
            self.assertEqual(audit.json()["audit"][0]["new"], "Card ending 0000 expires 12/2030")
            with closing(target.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM storefront_photos").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM storefront").fetchone()[0], 0)

    def test_changed_checkout_evidence_cannot_be_accepted(self):
        quote = self.quote()
        self.pay(quote)
        _, body = self.frozen(quote)
        body["items"][0]["recipe"] = "A changed recipe after payment"
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE storefront_payment_sessions SET checkout=? WHERE request_key=?",
                       (json.dumps(body, sort_keys=True, separators=(",", ":")), quote["request_key"]))
        before = self.ledger()
        response = self.owner.post("/api/web-orders/card/" + quote["request_key"], json={"action": "accept"})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn("evidence", response.json()["error"].lower())
        self.assertEqual(self.ledger(), before)
        self.gateway.authorize.assert_called_once()


if __name__ == "__main__":
    import unittest
    unittest.main()
