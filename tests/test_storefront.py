"""Signed-in editing and safe publication on a disposable POS."""
from contextlib import closing
from io import BytesIO
import json
import os
from unittest.mock import patch
import unittest
from zipfile import ZipFile
from PIL import Image

import test_locations


class StorefrontTest(unittest.TestCase):
    def setUp(self):
        fixture = test_locations.LocationTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture, self.main, self.admin = fixture, fixture.main, fixture.owner
        self.guest = fixture.client()
        self.base = "/api/admin/storefront"

    def api(self, verb, suffix="", body=None, *, status=200, client=None):
        response = (client or self.admin).request(verb, self.base + suffix, json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response

    def insert_products(self):
        with closing(self.main.get_rw()) as db, db:
            db.executemany("INSERT INTO catalog(fn_id,sku,name,price,cost,category) VALUES(?,?,?,?,?,?)", [
                ("public-internal-reference", "VASE", "Garden vase", 55.25, 13.75, "Signature"),
                ("secret-internal-reference", "PRIVATE", "In-store only", 42, 8.25, "Staff products"),
            ])

    def test_publish_snapshot_keeps_draft_and_internal_catalog_private(self):
        self.insert_products()
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.assertEqual(self.guest.get("/shop/").status_code, 404)
            self.api("GET", client=self.guest, status=403)
            sales, _, _ = self.fixture.add_staff("website-sales", [(1, "sales")])
            self.api("GET", client=sales, status=403)
            self.api("POST", "/publish", {"revision":0}, client=sales, status=403)
            first = self.api("GET").json()
            self.assertEqual(first["revision"], 0)
            preview = self.api("GET", "/preview/")
            self.assertEqual(preview.headers["X-Robots-Tag"], "noindex, nofollow")
            self.assertNotIn('rel="canonical"', preview.text)

            photo_file = BytesIO()
            Image.new("RGB", (12, 14), "pink").save(photo_file, format="PNG")
            upload = self.admin.post(self.base + "/photos", content=photo_file.getvalue())
            self.assertEqual(upload.status_code, 200, upload.text)
            photo = upload.json()["photo"]
            self.api("GET", "/photos/" + photo, client=self.guest, status=403)
            draft = {"shop": {"name":"Sample & Stem", "phone":"804-555-0123", "website_url":"https://shop.example.test",
                              "headline":"Flowers for the occasion", "intro":"Arrangements made in town."},
                     "locations":[{"name":"Main shop", "city":"Sample", "region":"VA", "address":"14 Flower Lane"}],
                     "areas":[{"name":"West Point", "region":"VA", "zips":"23181", "description":"Call for Saturday delivery."}],
                     "products":[{"sku":"VASE", "fn_id":"public-internal-reference", "photo":photo, "availability":"available",
                                  "description":"Fresh flowers </script><script>alert(1)</script>", "photo_alt":"Pink flowers"}],
                     "pages":[{"title":"Weddings", "description":"View the floral portfolio."}],
                     "redirects":[{"old":"/old-vase.html","new":"/products/garden-vase/"}]}
            saved = self.api("PUT", body={"revision":0,"draft":draft}).json()
            self.assertEqual(saved["catalog"][0]["price"], 5525)
            saved_product = saved["draft"]["products"][0]
            self.assertEqual(saved_product["slug"], "garden-vase")
            self.api("PUT", body={"revision":0,"draft":draft}, status=409)
            private_path = "/preview/products/garden-vase/"
            self.assertIn("Garden vase", self.api("GET", private_path).text)
            self.api("GET", private_path, client=self.guest, status=403)
            self.assertEqual(self.guest.get("/shop/assets/" + photo).status_code, 404)

            now = self.api("POST", "/publish", {"revision":1}).json()
            self.assertEqual(now["revision"], 2)
            page = self.guest.get("/shop/products/garden-vase/")
            self.assertEqual(page.status_code, 200, page.text)
            self.assertEqual(self.guest.head("/shop/products/garden-vase/").status_code, 200)
            self.assertIn('rel="canonical" href="https://shop.example.test/products/garden-vase/"', page.text)
            self.assertIn('<script type="application/ld+json">', page.text)
            self.assertNotIn("<script>alert(1)</script>", page.text)
            self.assertIn("../../assets/" + photo, page.text)
            self.assertIn("$55.25", page.text)
            live_image = self.guest.get("/shop/assets/" + photo)
            self.assertEqual(live_image.headers["content-type"], "image/png")
            self.assertEqual(self.guest.get("/shop/old-vase.html").headers["location"], "products/garden-vase/")
            self.assertEqual(self.guest.get("/shop/products/garden-vase").headers["location"], "garden-vase/")
            sitemap = self.guest.get("/shop/sitemap.xml").text
            self.assertIn("https://shop.example.test/delivery/west-point/", sitemap)
            self.assertIn("https://shop.example.test/pages/weddings/", sitemap)
            feed = self.guest.get("/shop/storefront.json").json()
            self.assertEqual(feed["schema_version"], 1)
            self.assertEqual([row["sku"] for row in feed["products"]], ["VASE"])
            encoded = json.dumps(feed)
            for private in ("In-store only", "Staff products", "internal-reference", "13.75", '"cost"'):
                self.assertNotIn(private, encoded)

            archive = self.api("GET", "/download").content
            with ZipFile(BytesIO(archive)) as bundle:
                self.assertIsNone(bundle.testzip())
                self.assertIn("index.html", bundle.namelist())
                self.assertIn("assets/" + photo, bundle.namelist())
                self.assertIn("products/garden-vase/index.html", bundle.namelist())
                self.assertEqual(bundle.read("_redirects"), b"/old-vase.html /products/garden-vase/ 301\n")
                self.assertEqual(json.loads(bundle.read("storefront.json")), feed)

            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE catalog SET sku='NEW-VASE',name='New name',price=65 WHERE sku='VASE'")
            edited = now["draft"]
            edited["shop"]["headline"] = "A new draft"
            self.api("PUT", body={"revision":2,"draft":edited})
            self.assertNotIn("A new draft", self.guest.get("/shop/").text)
            self.assertIn("A new draft", self.api("GET", "/preview/").text)
            self.assertEqual(self.guest.get("/shop/storefront.json").json()["products"][0]["price_cents"], 5525)
            self.api("POST", "/publish", {"revision":3})
            current = self.guest.get("/shop/storefront.json").json()["products"][0]
            self.assertEqual((current["price_cents"], current["sku"], current["slug"]), (6500, "NEW-VASE", "garden-vase"))
            self.api("POST", "/unpublish", {"revision":4})
            self.assertEqual(self.guest.get("/shop/sitemap.xml").status_code, 404)
            self.api("GET", "/download", status=400)

    def test_validation_and_opt_in_public_hosting(self):
        model = self.api("GET").json()
        draft = model["draft"]
        draft["shop"].update(name="Sample shop", phone="8045550123", website_url="https://shop.example.test")
        for bad in ("javascript:alert(1)", "http://shop.example.test", "https://user@shop.example.test"):
            self.api("PUT", body={"revision":0,"draft":{**draft,"shop":{**draft["shop"],"order_url":bad}}}, status=400)
        draft["redirects"] = [{"old":"/retired", "new":"/missing/"}]
        self.api("PUT", body={"revision":0,"draft":draft})
        self.api("POST", "/publish", {"revision":1}, status=400)
        draft["redirects"] = []
        self.api("PUT", body={"revision":1,"draft":draft})
        self.api("POST", "/publish", {"revision":2})
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "0"}):
            self.assertEqual(self.guest.get("/shop/").status_code, 404)
        self.api("GET", "/download")
