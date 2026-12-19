"""Integration checks with disposable shops only."""
from contextlib import closing
import os
from unittest.mock import patch
import unittest

import test_storefront
from tools.audit_storefront import audit


class SeoTest(unittest.TestCase):
    def setUp(self):
        fixture = test_storefront.StorefrontTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.api, self.main, self.client = fixture.api, fixture.main, fixture.guest
        self.origin = "https://flowers.example.test"
        self.enterContext(patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC":"1",
            "POS_STOREFRONT_ORIGIN":self.origin, "POS_STOREFRONT_ALIASES":"old.example.test",
            "POS_STOREFRONT_DESIGN":"virginia-heritage"}))
        self.draft = {"shop":{"name":"Sample", "phone":"5551234", "website_url":self.origin,
                               "heritage_layout":"bloom"}}

    def publish(self, count=1):
        with closing(self.main.get_rw()) as db, db:
            db.executemany("INSERT INTO catalog(fn_id,sku,name,price) VALUES(?,?,?,10)",
                           [(str(i), f"SKU{i}", f"Flower {i}") for i in range(count)])
        self.draft.setdefault("products", [{"sku":f"SKU{i}", "fn_id":str(i)} for i in range(count)])
        self.api("PUT", body={"revision":0,"draft":self.draft})
        self.api("POST", "/publish", {"revision":1})
        self.api("POST", "/activation", {"revision":2,"enabled":True})

    def test_audit(self):
        self.publish()
        def fetch(url, method="GET"):
            return self.client.request(method, url)
        report = audit(self.origin, fetch, ["/products/flower-0/"], ["https://old.example.test"])
        self.assertEqual(report["errors"], [])
        self.assertNotIn("/checkout/", report["pages"])
        self.assertIn("missing from sitemap /products/missing/",
                      audit(self.origin, fetch, ["/products/missing/"])["errors"])
        for path in ("/api/admin/storefront/preview/", "/checkout/", "/timeclock", "/api/orders",
                     "/customer/account/", "/storefront.json", "/nonexistent", "/website-visitor/history"):
            result = self.client.get(path)
            self.assertIn("noindex", result.headers["x-robots-tag"], path)
            self.assertIn("no-store", result.headers["cache-control"], path)

    def test_prices_and_gallery(self):
        import json
        import re
        from app import storefront_orders, storefront_pages
        self.draft["products"] = [{"sku":"SKU0", "fn_id":"0", "availability":"available",
                                   "sizes":[{"name":"As Shown","price":"20"},
                                            {"name":"Half Dozen","price":"10"}]}]
        self.publish()
        detail = self.client.get("/products/flower-0/").text
        for page in (detail, self.client.get("/catalog/").text):
            self.assertIn("From $10.00 · Half Dozen · As shown $20.00", page)
        self.assertIn('data-selected-price aria-live="polite">As Shown · $20.00', detail)
        schema = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', detail)[1])
        self.assertEqual([o["price"] for o in schema["offers"]], ["20.00", "10.00"])
        data = self.client.get("/storefront.json").json()
        for index, label, cents in ((0,"As Shown",2000), (1,"Half Dozen",1000)):
            lines = storefront_orders.catalog_lines([("flower-0",index,label,1,cents)], data)
            self.assertEqual(lines[0]["unit_cents"], cents)
        item = data["products"][0]
        item.update(availability="call", photo="a"*32+".jpg", gallery=[{"photo":"b"*32+".png"}])
        markup = storefront_pages.structured(data, "/products/flower-0/", "products", item)
        self.assertNotIn('"offers"', markup)
        self.assertIn('"image":["https://', markup)
        self.assertTrue(storefront_pages.online_orderable(item))

    def test_image_cache_and_dimensions(self):
        from io import BytesIO
        from PIL import Image
        from app import storefront
        buf = BytesIO()
        Image.new("RGB", (900, 600), "red").save(buf, format="PNG")
        photo = storefront.upload(self.main, buf.getvalue())["photo"]
        self.draft["shop"]["logo"] = photo
        self.draft["products"] = [{"sku":"SKU0","fn_id":"0","photo":photo}]
        path = "/assets/" + photo
        self.assertEqual(self.client.get(path).status_code, 404)
        with closing(self.main.get_rw()) as db, db:
            db.execute("DELETE FROM storefront_image_sizes")
        self.publish()
        detail = self.client.get("/products/flower-0/")
        self.assertIn('width="900" height="600"', detail.text)
        self.assertIn('fetchpriority="high"', detail.text)
        for suffix in ("", "?width=320", "?width=640"):
            r = self.client.get(path + suffix)
            self.assertIn("public, max-age=300", r.headers["cache-control"])
            self.assertEqual(Image.open(BytesIO(r.content)).width, int(suffix[7:] or "900"))
        for url in ("/assets/site.css", "/assets/theme.css", "/assets/cart.js"):
            self.assertIn("public, max-age=60", self.client.head(url).headers["cache-control"])
        for url in ("/", "/assets/storefront-payment.js", "/assets/cardpointe-tokenizer.js",
                    "/storefront.json", "/checkout/", path+"?width=bogus"):
            self.assertIn("no-store", self.client.get(url).headers["cache-control"])
        self.assertIn("no-store", self.api("GET", "/preview" + path).headers["cache-control"])
        self.api("POST", "/unpublish", {"revision":3})
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_full_catalog_search(self):
        self.publish(493)
        url = "/catalog/"
        page = self.client.get(url)
        self.assertLess(len(page.content), 200_000)
        self.assertEqual(page.text.count('class="product-card"'), 48)
        self.assertIn('href="?page=2"', page.text)
        later = self.client.get(url+"?page=11")
        self.assertEqual(later.text.count('class="product-card"'), 13)
        self.assertIn('rel="canonical" href="https://flowers.example.test/catalog/?page=11"', later.text)
        self.assertIn("Page 11", later.text)
        self.assertEqual(self.client.get(url+"?page=12").status_code, 404)
        for q in ("?q=skU492", "?q=flower+492&min=10&max=10"):
            page = self.client.get(url+q)
            self.assertEqual(page.text.count('class="product-card"'), 1)
            self.assertIn("Flower 492", page.text)
            self.assertIn("noindex", page.headers["x-robots-tag"])
            self.assertNotIn('rel="canonical"', page.text)
        self.assertIn('?q=flower&amp;page=2', self.client.get(url+'?q=flower').text)
        self.assertIn("Flower 492", self.api("GET","/preview/catalog/?q=sku492").text)
        with patch.dict(os.environ, {"POS_STOREFRONT_DESIGN":"reference-botanical"}):
            self.assertIn("Flower 492", self.client.get(url+"?page=11").text)
            self.assertIn('href="?page=2"', self.client.get(url).text)


class PaginationTest(unittest.TestCase):
    def test_complete_union(self):
        from app.storefront_pages import listing_page
        for count in (0, 1, 48, 49, 493, 3000):
            data = {"products":list(range(count)), "collections":[]}
            pages = max(1, (count+47)//48)
            rows = []
            for page in range(1, pages+1):
                batch = listing_page(data, "catalog", None, f"page={page}")
                self.assertEqual(batch["listing"]["pages"], pages)
                rows.extend(batch["products"])
            self.assertEqual(rows, data["products"])
            self.assertIsNone(listing_page(data,"catalog",None,f"page={pages+1}"))

    def test_parent_and_price_filters(self):
        from app.storefront_pages import listing_page
        parent = {"name":"Gifts","id":"p"}
        data = {"products":[{"category_ids":["c"],"availability":status,"price_cents":5500,
                             "sizes":[{"price":"65.00","name":"Large"}]} for status in ("sold-out","call")],
                "collections":[parent,{"id":"c","name":"Flowers","parent_id":"p"}]}
        self.assertEqual(len(listing_page(data,"collections",parent,"")["products"]), 2)
        result = listing_page(data,"catalog",None,"min=65&max=65&group=p&available=1")
        self.assertEqual([r["availability"] for r in result["products"]], ["call"])
