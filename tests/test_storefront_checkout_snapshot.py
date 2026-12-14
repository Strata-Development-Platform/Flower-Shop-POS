"""Checkout extras use published products without exposing hidden collections."""
from contextlib import closing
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
                stock_quantity=-1, **details):
        with closing(self.main.get_rw()) as db, db:
            db.execute("""INSERT INTO catalog
                (fn_id,sku,name,price,category,disabled,stock_status,stock_quantity)
                VALUES(?,?,?,?,?,?,?,?)""",
                (sku, sku, title, price, "", disabled, stock_status, stock_quantity))
        return {"sku": sku, "fn_id": sku, "availability": "available", **details}

    def draft(self, **details):
        return {"shop": {"name": "Flower shop", "phone": "8045550101",
                         "website_url": "https://flowers.example.test"}, **details}

    def snapshot(self, **details):
        with closing(self.main.get_db()) as db:
            draft = self.storefront.normalize(db, self.draft(**details))
            return self.storefront.snapshot(db, draft, publish=True)

    def api(self, method, suffix="", body=None):
        response = self.admin.request(method, "/api/admin/storefront" + suffix, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response

    def test_hidden_addon_descendants_remain_checkout_choices_only(self):
        collections = [
            {"id": "extras", "name": "Website Addons", "enabled": False},
            {"id": "fn115", "name": "Chocolates", "parent_id": "extras"},
            {"id": "truffles", "name": "Truffles", "parent_id": "fn115"},
            {"id": "balloons", "name": "Balloons", "parent_id": "extras"},
            {"id": "plush", "name": "Stuffed animals", "parent_id": "extras"},
            {"id": "flowers", "name": "Flowers"},
        ]
        data = self.snapshot(collections=collections, products=[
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
        data = self.snapshot(collections=[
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

    def test_unassigned_groups_offer_only_valid_listed_checkout_products(self):
        data = self.snapshot(addon_groups=[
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

    def test_product_specific_custom_addon_assignments_remain_available(self):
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
        self.assertEqual(data["checkout_addon_products"], ["greeting-card", "satin-ribbon"])
        self.assertEqual(data["collections"], [])

    def test_groups_assigned_to_products_keep_strict_publication_validation(self):
        with self.assertRaisesRegex(ValueError, "must be another listed product"):
            self.snapshot(addon_groups=[{"name": "Finishing touches", "addon_skus": "MISSING"}],
                          products=[self.product("FLOWERS", "Garden vase",
                                                 addon_group="Finishing touches")])

    def test_published_checkout_does_not_follow_unpublished_group_edits(self):
        draft = self.draft(addon_groups=[{"name": "Checkout Add-Ons", "addon_skus": "CHOCO"}],
                           products=[self.product("CHOCO", "Chocolate truffles"),
                                     self.product("BEAR", "Teddy bear", listed=False)])
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()["draft"]
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            saved["addon_groups"][0]["addon_skus"] = "BEAR"
            saved["products"][1]["listed"] = True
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
