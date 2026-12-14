"""Checkout extras use published products without exposing hidden collections."""
from contextlib import closing
import json
import os
import unittest
from unittest.mock import patch

import test_locations


class StorefrontCheckoutSnapshotTest(unittest.TestCase):
    def setUp(self):
        fixture = test_locations.LocationTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.main, self.admin, self.guest = fixture.main, fixture.owner, fixture.client()
        from app import storefront, storefront_pages
        self.storefront, self.pages = storefront, storefront_pages

    def product(self, sku, title, *, price=15, disabled=0, stock_status="untracked",
                stock_quantity=-1, catalog_category="", **details):
        with closing(self.main.get_rw()) as db, db:
            db.execute("""INSERT INTO catalog
                (fn_id,sku,name,price,category,disabled,stock_status,stock_quantity)
                VALUES(?,?,?,?,?,?,?,?)""",
                (sku, sku, title, price, catalog_category, disabled, stock_status, stock_quantity))
        return {"sku": sku, "fn_id": sku, "availability": "available", **details}

    def draft(self, **details):
        return {"shop": {"name": "Flower shop", "phone": "8045550101",
                         "website_url": "https://flowers.example.test"}, **details}

    def normalized_draft(self, *, legacy=False, **details):
        with closing(self.main.get_db()) as db:
            draft = self.storefront.normalize(db, self.draft(**details))
        if legacy:
            del draft["checkout_addons_version"]
            for item, original in zip(draft["products"], details.get("products", [])):
                if "checkout_addon" not in original:
                    del item["checkout_addon"]
        return draft

    def legacy_draft(self, **details):
        draft = self.normalized_draft(legacy=True, **details)
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO storefront VALUES(1,1,?,NULL,NULL)", (self.storefront.serialized(draft),))
        return draft

    def snapshot(self, *, legacy=False, **details):
        draft = self.normalized_draft(legacy=legacy, **details)
        with closing(self.main.get_db()) as db:
            return self.storefront.snapshot(db, draft, publish=True)

    def api(self, method, suffix="", body=None, *, status=200):
        response = self.admin.request(method, "/api/admin/storefront" + suffix, json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response

    def test_legacy_hidden_addon_descendants_initialize_selected_checkboxes(self):
        collections = [
            {"id": "extras", "name": "Website Addons", "enabled": False},
            {"id": "fn115", "name": "Chocolates", "parent_id": "extras"},
            {"id": "truffles", "name": "Truffles", "parent_id": "fn115"},
            {"id": "balloons", "name": "Balloons", "parent_id": "extras"},
            {"id": "plush", "name": "Stuffed animals", "parent_id": "extras"},
            {"id": "flowers", "name": "Flowers"},
        ]
        data = self.snapshot(legacy=True, collections=collections, products=[
            self.product("CHOCO", "Chocolate truffles", category_ids=["truffles"]),
            self.product("BALLOON", "Birthday balloon", category_ids=["balloons"]),
            self.product("BEAR", "Teddy bear", category_ids=["plush"]),
            self.product("FLOWERS", "Garden vase", category_ids=["flowers"]),
        ])
        self.assertEqual(data["checkout_addon_products"],
                         ["chocolate-truffles", "birthday-balloon", "teddy-bear"])
        self.assertEqual([row["id"] for row in data["collections"]], ["flowers"])
        self.assertNotIn("/collections/website-addons/", self.pages.routes(data))
        self.assertNotIn("/collections/chocolates/", self.pages.routes(data))
        self.assertFalse(collections[0]["enabled"])
        markup = self.pages.checkout_addons(data, "/checkout/")
        for slug in data["checkout_addon_products"]:
            self.assertIn(f'data-product="{slug}"', markup)
        self.assertNotIn('data-product="garden-vase"', markup)

    def test_duplicate_category_names_keep_checkout_memberships_distinct(self):
        data = self.snapshot(legacy=True, collections=[
            {"id": "extras", "name": "Website Add-Ons", "enabled": False},
            {"id": "extra-gifts", "name": "Gift extras", "parent_id": "extras"},
            {"id": "gifts", "name": "Gifts"},
            {"id": "regular-gifts", "name": "Gift extras", "parent_id": "gifts"},
        ], products=[
            self.product("CHOCO", "Checkout chocolates", collection="Gift extras",
                         category_ids=["extra-gifts"]),
            self.product("GIFT", "Gift bouquet", collection="Gift extras",
                         category_ids=["regular-gifts"]),
        ])
        self.assertEqual(data["checkout_addon_products"], ["checkout-chocolates"])
        self.assertEqual([row["id"] for row in data["collections"]], ["gifts", "regular-gifts"])
        self.assertEqual([row["slug"] for row in self.pages.checkout_addon_candidates(data)],
                         ["checkout-chocolates"])

    def test_ordinary_disabled_collections_do_not_become_checkout_choices(self):
        data = self.snapshot(collections=[
            {"id": "old", "name": "Past seasons", "enabled": False},
            {"id": "old-roses", "name": "Roses", "parent_id": "old"},
            {"id": "fresh", "name": "Fresh flowers"},
        ], products=[self.product("ROSES", "Rose bouquet", category_ids=["old-roses"])])
        self.assertEqual(data["checkout_addon_products"], [])
        self.assertEqual([row["id"] for row in data["collections"]], ["fresh"])
        self.assertNotIn("/collections/past-seasons/", self.pages.routes(data))
        self.assertNotIn("/collections/roses/", self.pages.routes(data))
        self.assertEqual(self.pages.checkout_addons(data, "/checkout/"), "")

    def test_checkout_metadata_requires_listed_and_purchasable_products(self):
        products = [
            self.product("READY", "Ready extra"),
            self.product("PRIVATE", "Private extra", listed=False),
            self.product("SOLD", "Sold extra", availability="sold-out"),
            self.product("DISABLED", "Disabled extra", disabled=1),
            self.product("OUT", "Out of stock extra", stock_status="out-of-stock"),
            self.product("EMPTY", "Empty stock extra", stock_quantity=0),
            self.product("UNKNOWN", "Unpriced extra", price=None),
            self.product("EXTERNAL", "External extra", order_url="https://orders.example.test/extra"),
            self.product("SIZES", "Size choice extra", price=None,
                         sizes=[{"name": "Small", "price": "9.50"}]),
            self.product("FREE", "Free extra", price=0),
        ]
        for product in products:
            product["category_ids"] = ["extras"]
            product["checkout_addon"] = True
        data = self.snapshot(collections=[{"id": "extras", "name": "Add-ons", "enabled": False}],
                             products=products)
        self.assertEqual(data["checkout_addon_products"],
                         ["ready-extra", "size-choice-extra", "free-extra"])
        self.assertNotIn("PRIVATE", [row["sku"] for row in data["products"]])
        self.assertTrue(all(row["availability"] == "sold-out" for row in data["products"]
                            if row["sku"] in {"DISABLED", "OUT", "EMPTY"}))
        markup = self.pages.checkout_addons(data, "/checkout/")
        self.assertIn('data-cents="950"', markup)
        self.assertIn('data-cents="0"', markup)
        self.assertNotIn('data-product="unpriced-extra"', markup)

    def test_legacy_unassigned_groups_initialize_existing_checkout_choices(self):
        data = self.snapshot(legacy=True, addon_groups=[
            {"name": "Checkout Add-Ons", "addon_skus":
             "BALLOON\nPRIVATE\nMISSING\nEXTERNAL\nSOLD\nUNKNOWN\nSIZES"},
            {"name": "Finishing touches", "addon_skus": "balloon\nCARD"},
        ], products=[
            self.product("FLOWERS", "Garden vase"),
            self.product("BALLOON", "Birthday balloon"),
            self.product("PRIVATE", "Private extra", listed=False),
            self.product("EXTERNAL", "External extra", order_url="https://orders.example.test/extra"),
            self.product("SOLD", "Sold extra", availability="sold-out"),
            self.product("UNKNOWN", "Unpriced extra", price=None),
            self.product("SIZES", "Size choice extra", price=None,
                         sizes=[{"name": "Large", "price": "20"}]),
            self.product("CARD", "Greeting card"),
        ])
        self.assertEqual(data["checkout_addon_products"],
                         ["birthday-balloon", "size-choice-extra", "greeting-card"])
        self.assertEqual(data["collections"], [])
        self.assertNotIn("addon_groups", data)
        self.assertTrue(all(row["addon_products"] == [] for row in data["products"]))
        self.assertNotIn("PRIVATE", [row["sku"] for row in data["products"]])

    def test_product_specific_suggestions_do_not_select_checkout_extras(self):
        data = self.snapshot(
            collections=[{"id": "gifts", "name": "Gift selection", "enabled": False}],
            addon_groups=[{"name": "Finishing touches", "addon_skus": "CARD"}],
            products=[
                self.product("FLOWERS", "Garden vase", addon_group="Finishing touches",
                             addon_skus="RIBBON"),
                self.product("CARD", "Greeting card", category_ids=["gifts"]),
                self.product("RIBBON", "Satin ribbon", category_ids=["gifts"]),
            ])
        self.assertEqual(data["products"][0]["addon_products"], ["greeting-card", "satin-ribbon"])
        self.assertEqual(data["products"][0]["addon_label"], "Finishing touches")
        self.assertEqual(data["checkout_addon_products"], [])
        self.assertEqual(data["collections"], [])

    def test_groups_assigned_to_products_keep_strict_publication_validation(self):
        with self.assertRaisesRegex(ValueError, "must be another listed product"):
            self.snapshot(addon_groups=[{"name": "Finishing touches", "addon_skus": "MISSING"}],
                          products=[self.product("FLOWERS", "Garden vase",
                                                 addon_group="Finishing touches")])

    def test_new_products_default_unchecked_even_with_legacy_associations(self):
        draft = self.draft(
            collections=[{"id": "extras", "name": "Website Add-ons", "enabled": False}],
            addon_groups=[{"name": "Finishing touches", "addon_skus": "CARD"}],
            checkout_addon_products=["greeting-card", "satin-ribbon"],
            products=[self.product("FLOWERS", "Garden vase", addon_group="Finishing touches",
                                   addon_skus="RIBBON"),
                      self.product("CARD", "Greeting card", category_ids=["extras"]),
                      self.product("RIBBON", "Satin ribbon", collection="Website Add-ons")])
        saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()["draft"]
        self.assertEqual(saved["checkout_addons_version"], 1)
        self.assertTrue(all(row["checkout_addon"] is False for row in saved["products"]))
        self.assertNotIn("checkout_addon_products", saved)
        self.assertFalse(self.admin.get("/api/catalog?q=CARD").json()[0]["details"]["checkout_addon"])
        with closing(self.main.get_db()) as db:
            public = self.storefront.snapshot(db, saved, publish=True)
        self.assertEqual(public["checkout_addon_products"], [])
        self.assertEqual(public["products"][0]["addon_products"], ["greeting-card", "satin-ribbon"])

    def test_legacy_choices_can_be_unchecked_saved_reloaded_and_published(self):
        legacy = self.legacy_draft(
            collections=[{"id": "extras", "name": "Website Add-ons", "enabled": False}],
            addon_groups=[{"name": "Finishing touches", "addon_skus": "CARD\nRIBBON"}],
            products=[self.product("FLOWERS", "Garden vase", addon_group="Finishing touches",
                                   addon_skus="RIBBON"),
                      self.product("CARD", "Greeting card", category_ids=["extras"]),
                      self.product("RIBBON", "Satin ribbon", category_ids=["extras"], checkout_addon=False),
                      self.product("PLAIN", "Plain gift")])
        before = self.storefront.serialized(legacy)
        saved = self.api("GET").json()
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(saved["draft"]["checkout_addons_version"], 1)
        self.assertEqual([row["checkout_addon"] for row in saved["draft"]["products"]],
                         [False, True, False, False])
        self.assertTrue(self.admin.get("/api/catalog?q=CARD").json()[0]["details"]["checkout_addon"])
        self.api("GET", "/preview/")
        with closing(self.main.get_db()) as db:
            self.assertEqual(tuple(db.execute("SELECT revision,draft,published FROM storefront").fetchone()),
                             (1, before, None))
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            edited = saved["draft"]
            edited["products"][1]["checkout_addon"] = False
            edited["products"][3]["checkout_addon"] = True
            edited["checkout_addon_products"] = ["greeting-card", "satin-ribbon"]
            self.api("PUT", body={"revision": 3, "draft": edited})
            reloaded = self.api("GET").json()["draft"]
            self.assertEqual([row["checkout_addon"] for row in reloaded["products"]],
                             [False, False, False, True])
            self.assertEqual(reloaded["addon_groups"], edited["addon_groups"])
            self.assertEqual(reloaded["products"][1]["category_ids"], ["extras"])
            self.assertNotIn("checkout_addon_products", reloaded)
            live = self.guest.get("/checkout/")
            self.assertIn('data-checkout-addon data-product="greeting-card"', live.text)
            self.assertNotIn('data-checkout-addon data-product="plain-gift"', live.text)
            self.api("POST", "/publish", {"revision": 4})
            public = self.guest.get("/storefront.json").json()
            self.assertEqual(public["checkout_addons_version"], 1)
            self.assertEqual(public["checkout_addon_products"], ["plain-gift"])
            self.assertEqual(public["products"][0]["addon_products"], ["greeting-card", "satin-ribbon"])
            live = self.guest.get("/checkout/")
            self.assertIn('data-checkout-addon data-product="plain-gift"', live.text)
            self.assertNotIn('data-checkout-addon data-product="greeting-card"', live.text)
            self.assertNotIn('data-checkout-addon data-product="satin-ribbon"', live.text)
            self.assertFalse(self.admin.get("/api/catalog?q=CARD").json()[0]["details"]["checkout_addon"])

    def test_later_category_group_and_suggestion_edits_do_not_select_products(self):
        draft = self.draft(
            collections=[{"id": "selection", "name": "Flowers"}],
            products=[self.product("CHOCO", "Chocolate truffles", category_ids=["selection"]),
                      self.product("PLAIN", "Plain gift", checkout_addon=True),
                      self.product("FLOWERS", "Garden vase")])
        saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()["draft"]
        saved["collections"][0]["name"] = "Add-ons"
        saved["addon_groups"] = [{"name": "Finishing touches", "addon_skus": "CHOCO\nNEW"}]
        saved["products"][2].update(addon_group="Finishing touches", addon_skus="CHOCO\nNEW")
        saved["products"].append(self.product("NEW", "New gift", category_ids=["selection"]))
        saved["checkout_addon_products"] = ["chocolate-truffles", "new-gift"]
        # An older client may omit the schema marker and checkbox fields. Their
        # defaults must come from saved choices, never from changed associations.
        del saved["checkout_addons_version"]
        del saved["products"][0]["checkout_addon"]
        del saved["products"][1]["checkout_addon"]
        saved = self.api("PUT", body={"revision": 1, "draft": saved}).json()["draft"]
        self.assertEqual([row["checkout_addon"] for row in saved["products"]], [False, True, False, False])
        with closing(self.main.get_db()) as db:
            public = self.storefront.snapshot(db, saved, publish=True)
        self.assertEqual(public["checkout_addon_products"], ["plain-gift"])
        self.assertEqual(public["products"][2]["addon_products"], ["chocolate-truffles", "new-gift"])

    def test_checkbox_and_schema_values_are_strictly_typed(self):
        draft = self.draft(products=[self.product("CARD", "Greeting card")])
        for value in (None, 0, 1, -1, 0.0, 1.0, "true", "false", "", [], {}):
            with self.subTest(checkbox=value):
                draft["products"][0]["checkout_addon"] = value
                response = self.api("PUT", body={"revision": 0, "draft": draft}, status=400)
                self.assertIn("checkout add-on", response.json()["error"])
        draft["products"][0]["checkout_addon"] = False
        for value in (None, True, False, 1.0, "1", 0, 2):
            with self.subTest(version=value):
                draft["checkout_addons_version"] = value
                self.api("PUT", body={"revision": 0, "draft": draft}, status=400)
        self.assertEqual(self.api("GET").json()["revision"], 0)

    def test_versioned_data_never_infers_missing_checkbox_fields(self):
        data = self.normalized_draft(
            collections=[{"id": "extras", "name": "Add-ons"}],
            addon_groups=[{"name": "Finishing touches", "addon_skus": "CARD"}],
            products=[self.product("CARD", "Greeting card", category_ids=["extras"])])
        del data["products"][0]["checkout_addon"]
        data["checkout_addon_products"] = ["greeting-card"]
        initialized = self.storefront.initialize_checkout_addons(data)
        self.assertFalse(initialized["products"][0]["checkout_addon"])
        self.assertNotIn("checkout_addon", data["products"][0])
        with closing(self.main.get_db()) as db:
            self.assertEqual(self.storefront.snapshot(db, initialized)["checkout_addon_products"], [])

    def test_legacy_memberships_and_catalog_fallbacks_initialize_once(self):
        self.legacy_draft(products=[
            self.product("CATALOG", "Catalog extra", catalog_category="Website Add-ons"),
            self.product("EMPTY", "Unassigned extra", category_ids=[], catalog_category="Website Add-ons"),
            self.product("PRIMARY", "Primary extra", collection="Add-on"),
            self.product("ADDITIONAL", "Additional extra", additional_collections="Birthday\nAdd-ons"),
            self.product("FLOWERS", "Garden vase", addon_skus="REFERENCED"),
            self.product("REFERENCED", "Referenced extra"),
            self.product("FALSE", "Unchecked extra", collection="Add-ons", checkout_addon=False),
        ])
        draft = self.api("GET").json()["draft"]
        self.assertEqual([row["checkout_addon"] for row in draft["products"]],
                         [True, False, True, True, False, True, False])
        self.api("PUT", body={"revision": 1, "draft": draft})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET category='Add-ons' WHERE sku='EMPTY'")
            db.execute("UPDATE catalog SET category='Flowers' WHERE sku='CATALOG'")
        self.assertEqual([row["checkout_addon"] for row in self.api("GET").json()["draft"]["products"]],
                         [True, False, True, True, False, True, False])

    def test_pos_category_edits_freeze_legacy_choices_before_a_draft_save(self):
        self.legacy_draft(products=[
            self.product("OLD", "Existing extra", catalog_category="Add-ons"),
            self.product("REGULAR", "Regular product", catalog_category="Flowers")])
        self.assertEqual([row["checkout_addon"] for row in self.api("GET").json()["draft"]["products"]],
                         [True, False])
        for sku, category in (("OLD", "Flowers"), ("REGULAR", "Add-ons")):
            row = self.admin.get("/api/catalog?page=1&q=" + sku).json()["rows"][0]
            response = self.admin.put(f'/api/catalog/products/{row["id"]}', json={
                "sku": row["sku"], "name": row["name"], "price": str(row["price"]),
                "category": category, "original_sku": row["sku"], "original_fn_id": row["fn_id"]})
            self.assertEqual(response.status_code, 200, response.text)
        saved = self.api("GET").json()["draft"]
        self.assertEqual([row["checkout_addon"] for row in saved["products"]], [True, False])
        with closing(self.main.get_db()) as db:
            persisted = json.loads(db.execute("SELECT draft FROM storefront").fetchone()[0])
        self.assertEqual(persisted["checkout_addons_version"], 1)
        self.assertEqual([row["checkout_addon"] for row in persisted["products"]], [True, False])

    def test_legacy_publication_initializes_from_its_own_saved_data(self):
        draft = self.draft(
            collections=[{"id": "extras", "name": "Website Add-ons", "enabled": False}],
            products=[self.product("CHOCO", "Chocolate truffles", checkout_addon=True),
                      self.product("BEAR", "Teddy bear", category_ids=["extras"], checkout_addon=False),
                      self.product("PRIVATE", "Private gift", listed=False)])
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()["draft"]
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            saved["products"][0]["checkout_addon"] = False
            saved["products"][1]["checkout_addon"] = True
            saved["products"][2].update(listed=True, checkout_addon=True)
            self.api("PUT", body={"revision": 3, "draft": saved})
            with closing(self.main.get_rw()) as db, db:
                published = json.loads(db.execute("SELECT published FROM storefront").fetchone()[0])
                del published["checkout_addons_version"]
                del published["products"][0]["checkout_addon"]
                published["checkout_addon_products"].append("teddy-bear")
                db.execute("UPDATE storefront SET published=?", (self.storefront.serialized(published),))
                before = tuple(db.execute("SELECT revision,draft,published FROM storefront").fetchone())
            with patch.object(self.storefront, "state", side_effect=AssertionError("Public pages must not read the draft.")):
                public = self.guest.get("/storefront.json")
                checkout = self.guest.get("/checkout/")
            self.assertEqual(public.status_code, 200, public.text)
            self.assertEqual(checkout.status_code, 200, checkout.text)
            self.assertEqual([row["checkout_addon"] for row in public.json()["products"]], [True, False])
            self.assertEqual(public.json()["checkout_addon_products"], ["chocolate-truffles"])
            self.assertNotIn("PRIVATE", [row["sku"] for row in public.json()["products"]])
            self.assertIn('data-checkout-addon data-product="chocolate-truffles"', checkout.text)
            self.assertNotIn('data-checkout-addon data-product="teddy-bear"', checkout.text)
            self.assertNotIn('data-product="private-gift"', checkout.text)
            with closing(self.main.get_db()) as db:
                self.assertEqual(tuple(db.execute("SELECT revision,draft,published FROM storefront").fetchone()), before)

    def test_live_stock_filters_checked_products_without_changing_selection(self):
        draft = self.draft(products=[self.product("CARD", "Greeting card", checkout_addon=True,
                                                 stock_status="in-stock", stock_quantity=1)])
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("PUT", body={"revision": 0, "draft": draft})
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            self.assertIn('data-checkout-addon data-product="greeting-card"', self.guest.get("/checkout/").text)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE catalog SET stock_quantity=0 WHERE sku='CARD'")
            self.assertNotIn('data-checkout-addon data-product="greeting-card"', self.guest.get("/checkout/").text)
            self.assertEqual(self.guest.get("/storefront.json").json()["checkout_addon_products"], [])
            self.assertTrue(self.api("GET").json()["draft"]["products"][0]["checkout_addon"])
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE catalog SET stock_quantity=1 WHERE sku='CARD'")
            self.assertIn('data-checkout-addon data-product="greeting-card"', self.guest.get("/checkout/").text)
            self.assertEqual(self.guest.get("/storefront.json").json()["checkout_addon_products"], ["greeting-card"])

    def test_published_checkout_does_not_follow_unpublished_checkbox_edits(self):
        draft = self.draft(addon_groups=[{"name": "Checkout Add-Ons", "addon_skus": "CHOCO"}],
                           products=[self.product("CHOCO", "Chocolate truffles", checkout_addon=True),
                                     self.product("BEAR", "Teddy bear", listed=False)])
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()["draft"]
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            saved["addon_groups"][0]["addon_skus"] = "BEAR"
            saved["products"][0]["checkout_addon"] = False
            saved["products"][1]["listed"] = True
            saved["products"][1]["checkout_addon"] = True
            self.api("PUT", body={"revision": 3, "draft": saved})
            public = self.guest.get("/storefront.json")
            self.assertEqual(public.status_code, 200, public.text)
            self.assertEqual(public.json()["checkout_addon_products"], ["chocolate-truffles"])
            self.assertEqual([row["slug"] for row in public.json()["products"]], ["chocolate-truffles"])
            checkout = self.guest.get("/checkout/")
            self.assertEqual(checkout.status_code, 200, checkout.text)
            self.assertIn('data-checkout-addon data-product="chocolate-truffles"', checkout.text)
            self.assertNotIn('data-product="teddy-bear"', checkout.text)
            with closing(self.main.get_db()) as db:
                _, edited, _, _ = self.storefront.state(db, self.main)
                self.assertEqual(self.storefront.snapshot(db, edited)["checkout_addon_products"],
                                 ["teddy-bear"])


if __name__ == "__main__":
    unittest.main()
