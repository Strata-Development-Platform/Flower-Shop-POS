"""Integration checks with disposable shops only."""
from contextlib import closing
import html
import json
import os
import re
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
            "POS_STOREFRONT_INDEXNOW_KEY":"",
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

    def test_displaying_hours_preserves_page_titles(self):
        from app import storefront_schedule as schedule

        self.draft["products"] = [{"sku": "SKU0", "fn_id": "0", "seo_title": "Roses & lilies"}]
        self.publish()
        paths = ["/", "/catalog/", "/delivery/", "/products/flower-0/"]
        def title(page):
            return page.partition("<title>")[2].partition("</title>")[0]

        original = {path: title(self.client.get(path).text) for path in paths}
        self.assertEqual(original["/products/flower-0/"], "Roses &amp; lilies")
        self.assertEqual(len(set(original.values())), len(paths))
        cfg = schedule.defaults()
        cfg["enabled"] = True
        with patch.object(schedule, "configuration", return_value=cfg):
            for path, expected in original.items():
                with self.subTest(path=path):
                    page = self.client.get(path).text
                    self.assertIn("Shop hours</summary>", page)
                    self.assertEqual(title(page), expected)
                    self.assertIn(f'<meta property="og:title" content="{expected}">', page)
                    self.assertIn(f'<meta name="twitter:title" content="{expected}">', page)

    def test_local_snippets_match_saved_preview_public_page_and_schema(self):
        self.draft["shop"]["headline"] = "Happy holidays!"
        self.draft["locations"] = [{"name": "Main", "city": "Ashland", "region": "VA"}]
        self.draft["collections"] = [{"name": "Birthday Flowers", "description": "Seasonal roses and lilies."}]
        self.draft["products"] = [{"sku": "SKU0", "fn_id": "0", "availability": "available",
                                   "collection": "Birthday Flowers", "description": "Roses & lilies. " * 24,
                                   "sizes": [{"name": "As shown", "price": "25.00"}]}]
        self.draft["areas"] = [{"name": "Ashland", "region": "VA"},
                               {"name": "23005", "kind": "zip", "region": "VA"},
                               {"name": "Hospitals & care", "kind": "facility", "region": "VA"}]
        self.publish()
        rows = {r["path"]: r for r in self.api("GET", "/check").json()["review"]}
        titles = {"/": "Ashland, VA Florist | Sample",
                  "/products/flower-0/": "Flower 0 in Ashland, VA | Sample",
                  "/collections/birthday-flowers/": "Birthday Flowers in Ashland, VA | Sample",
                  "/delivery/ashland/": "Flower delivery in Ashland, VA | Sample",
                  "/delivery/23005/": "Flower delivery to ZIP code 23005 | Sample",
                  "/delivery/hospitals-care/": "Flower delivery to Hospitals & care | Sample"}
        for path, title in titles.items():
            with self.subTest(path=path):
                row = rows[path]
                self.assertEqual(row["snippet"]["title"], title)
                self.assertEqual(row["automatic"], {"title": True, "description": True})
                desc = row["snippet"]["description"]
                self.assertLessEqual(len(desc), 160)
                public = self.client.get(path).text
                for page in (public, self.api("GET", "/preview" + path).text):
                    self.assertIn(f"<title>{html.escape(title)}</title>", page)
                    self.assertIn(f'name="description" content="{html.escape(desc)}"', page)
                if path.startswith(("/collections/", "/delivery/")):
                    schema = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', public)[1])
                    self.assertEqual((schema["name"], schema["description"]), (title, desc))
        self.assertEqual(rows["/"]["status"], "Unchanged")
        description = rows["/products/flower-0/"]["snippet"]["description"]
        for text in ("From $10.00", "As shown $25.00", "Roses & lilies", "Ashland, VA"):
            self.assertIn(text, description)
        self.assertNotIn("Happy holidays!", rows["/"]["snippet"]["title"])
        self.assertNotIn("Hospitals &amp; care, VA", self.client.get("/delivery/hospitals-care/").text)
        self.assertNotIn("automatic", self.client.get("/storefront.json").json()["products"][0])

    def test_each_search_field_can_be_custom_or_automatic(self):
        self.draft["locations"] = [{"name":"Main", "city":"Ashland", "region":"VA"}]
        self.draft["products"] = [{"sku":"SKU0", "fn_id":"0", "seo_title":"Fresh & local", "availability":"call-only"},
                                  {"sku":"SKU1", "fn_id":"1", "seo_description":"Our own copy."}]
        self.publish(2)
        self.draft["locations"][0]["city"] = "Aylett"
        self.api("PUT", body={"revision":3, "draft":self.draft})
        rows = {r["path"]: r for r in self.api("GET", "/check").json()["review"]}
        first, second = (rows[f"/products/flower-{i}/"] for i in range(2))
        self.assertEqual(first["automatic"], {"title":False, "description":True})
        self.assertEqual(second["automatic"], {"title":True, "description":False})
        self.assertEqual(first["snippet"]["title"], "Fresh & local")
        self.assertIn("Contact the shop to order", first["snippet"]["description"])
        self.assertIn("Ashland", first["published"]["description"])
        self.assertIn("Aylett", first["snippet"]["description"])
        self.assertEqual(second["snippet"]["description"], "Our own copy.")
        self.assertIn("Aylett", second["snippet"]["title"])
        self.assertIn("Ashland", second["published"]["title"])
        self.api("POST", "/publish", {"revision":4})
        self.assertIn("Fresh &amp; local", self.client.get(first["path"]).text)
        self.assertIn('name="description" content="Our own copy."', self.client.get(second["path"]).text)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=0 WHERE sku='SKU0'")
        self.assertIn('name="description" content="Sold out.', self.client.get(first["path"]).text)

    def test_local_titles_do_not_guess_or_repeat_a_branch(self):
        from app import storefront_pages as pages
        data = {"shop":{"name":"Sample"}, "locations":[]}
        def title(text):
            return pages.search_title(data, "pages", {}, text, pages.shop_locality(data))
        self.assertEqual(title("Weddings"), "Weddings | Sample")
        data["locations"] = [{"city": "Ashland", "region":"VA"}, {"city":"ASHLAND", "region":"VA"}]
        self.assertEqual(title("Weddings"), "Weddings in Ashland, VA | Sample")
        self.assertEqual(title("Ashland weddings"), "Ashland weddings | Sample")
        data["locations"].extend([{"city":"Aylett", "region":"VA"}, {"city":"Salem", "region":"VA"}])
        self.assertEqual(title("Weddings"), "Weddings | Sample")
        groups = [{"id":"1", "name":"Sympathy"}, {"id":"2", "name":"Birthday"},
                  {"parent_id":"1", "name":"Plants"}, {"parent_id":"2", "name":"Plants"}]
        data["collections"] = groups
        self.assertEqual(pages.search_title(data, "collections", groups[2], "Plants", ""),
                         "Plants | Sympathy | Sample")

    def test_indexnow_only_sends_public_changes_after_publication(self):
        from app import storefront_indexnow
        key = "sample-key-12345"
        self.enterContext(patch.dict(os.environ, POS_STOREFRONT_INDEXNOW_KEY=key))
        connection = self.enterContext(patch.object(storefront_indexnow, "HTTPSConnection"))
        client = connection.return_value
        client.getresponse.return_value.status = 202
        def sent():
            connection.assert_called_once_with("api.indexnow.org", timeout=5)
            client.request.assert_called_once()
            method, path, body, headers = client.request.call_args.args
            self.assertEqual((method, path), ("POST", "/indexnow"))
            payload = json.loads(body)
            self.assertEqual(payload["host"], "flowers.example.test")
            self.assertEqual(payload["key"], key)
            self.assertEqual(set(payload), {"host", "key", "urlList"})
            connection.reset_mock()
            return payload["urlList"]

        self.draft["products"] = [{"sku":"SKU0", "fn_id":"0"}, {"sku":"SKU1", "fn_id":"1"},
                                  {"sku":"SKU2", "fn_id":"2", "listed":False}]
        self.draft["redirects"] = [{"old":"/old.html", "new":"/catalog/"}]
        self.publish(3)
        self.assertTrue(self.api("GET").json()["indexnow_configured"])
        from xml.etree import ElementTree
        sitemap = ElementTree.fromstring(self.client.get("/sitemap.xml").content)
        urls = sorted(row.findtext("{*}loc") for row in sitemap)
        self.assertEqual(sent(), urls)
        self.assertNotIn(self.origin + "/checkout/", urls)
        self.assertNotIn(self.origin + "/products/flower-2/", urls)
        path = f"/{key}.txt"
        proof = self.client.get(self.origin + path)
        self.assertEqual((proof.status_code, proof.text), (200, key))
        self.assertIn("noindex", proof.headers["x-robots-tag"])
        self.assertEqual(self.client.get("https://old.example.test" + path).status_code, 404)
        self.assertNotIn(key, self.client.get("/storefront.json").text)
        self.api("GET", "/preview" + path, status=404)
        self.api("POST", "/publish", {"revision":3})
        self.draft["products"][0]["description"] = "A brighter arrangement."
        self.api("PUT", body={"revision":4, "draft":self.draft})
        self.api("GET", "/check")
        self.api("POST", "/publish", {"revision":4}, status=409)
        connection.assert_not_called()
        self.api("POST", "/publish", {"revision":5})
        self.assertEqual(sent(), [self.origin + "/products/flower-0/"])
        self.draft["products"][0]["listed"] = False
        self.api("PUT", body={"revision":6, "draft":self.draft})
        self.api("POST", "/publish", {"revision":7})
        removed = sent()
        self.assertIn(self.origin + "/products/flower-0/", removed)
        self.assertNotIn(self.origin + "/products/flower-1/", removed)
        self.assertNotIn(self.origin + "/old.html", removed)
        self.assertNotIn(self.origin + "/checkout/", removed)
        self.api("POST", "/unpublish", {"revision":8})
        connection.assert_not_called()
        self.assertNotEqual(self.client.get(self.origin + path).text, key)

    def test_indexnow_is_optional_and_cannot_break_publish(self):
        from app import storefront_indexnow
        send = self.enterContext(patch.object(storefront_indexnow, "submit", side_effect=TimeoutError))
        self.publish()
        self.assertFalse(self.api("GET").json()["indexnow_configured"])
        send.assert_not_called()
        with patch.dict(os.environ, POS_STOREFRONT_INDEXNOW_KEY="not valid!"):
            self.assertFalse(storefront_indexnow.verification_key(self.main))
        with patch.dict(os.environ, POS_STOREFRONT_INDEXNOW_KEY="sample-key-12345"):
            with patch.object(self.main, "LIVE_DEMO", True):
                self.assertFalse(storefront_indexnow.verification_key(self.main))
            self.draft["shop"]["seo_title"] = "A new public title"
            self.api("PUT", body={"revision":3, "draft":self.draft})
            with self.assertLogs(self.main.LOGGER, level="WARNING") as messages:
                self.api("POST", "/publish", {"revision":4})
            self.assertNotIn("sample-key-12345", str(messages.output))
            self.assertIn("<title>A new public title</title>", self.client.get("/").text)
            send.assert_called_once()

    def test_audit(self):
        self.publish()
        def fetch(url, method="GET"):
            return self.client.request(method, url)
        report = audit(self.origin, fetch, ["/products/flower-0/"], ["https://old.example.test"])
        self.assertEqual(report["errors"], [])
        def wrong_title(url, method="GET"):
            result = fetch(url, method)
            if url == self.origin + "/":
                from httpx import Response
                return Response(200, headers=result.headers,
                                content=result.content.replace(b"<title>Sample</title>", b"<title>Shop hours</title>"))
            return result
        self.assertIn("search and sharing title mismatch /", audit(self.origin, wrong_title)["errors"])
        self.assertNotIn("/checkout/", report["pages"])
        self.assertIn("missing from sitemap /products/missing/",
                      audit(self.origin, fetch, ["/products/missing/"])["errors"])
        for path in ("/api/admin/storefront/preview/", "/checkout/", "/timeclock", "/api/orders",
                     "/customer/account/", "/storefront.json", "/nonexistent", "/website-visitor/history"):
            result = self.client.get(path)
            self.assertIn("noindex", result.headers["x-robots-tag"], path)
            self.assertIn("no-store", result.headers["cache-control"], path)

    def test_extended_pictured_labels_and_manual_selection(self):
        from app import storefront_pages as pages, storefront_orders as orders
        sizes = [{"name":"Half Dozen — 6 roses","price":"75.00"},
                 {"name":"As Shown — 12 roses","price":"100.00"}]
        item = {"sizes":sizes, "price_cents":7500}
        self.assertEqual(pages.listing_price(item),
                         "From $75.00 · Half Dozen — 6 roses · As shown $100.00 · 12 roses")
        sizes[1]["name"] = "Deluxe (As Shown)"
        self.assertTrue(pages.listing_price(item).endswith("As shown $100.00 · Deluxe"))
        sizes.append({"name":"Large as shown", "price":"150.00"})
        self.assertIsNone(pages.pictured_choice(item, pages.price_choices(item)))
        sizes.append({"name":"Premium","price":"200.00","pictured":True})
        self.draft["products"] = [{"sku":"SKU0","fn_id":"0","availability":"available","sizes":sizes}]
        self.publish()
        data = self.client.get("/storefront.json").json()
        self.assertIn("As shown $200.00 · Premium", self.client.get("/catalog/").text)
        lines = orders.catalog_lines([("flower-0",3,"Premium",1,20000)], data)
        self.assertEqual(lines[0]["unit_cents"], 20000)
        for bad in (True, "yes"):
            sizes[1]["pictured"] = bad
            self.api("PUT", body={"revision":3,"draft":self.draft}, status=400)

    def test_optional_hide_sold_out_and_checkout_recheck(self):
        from app import storefront_orders as orders
        self.draft["shop"]["hide_sold_out"] = True
        self.draft["products"] = [{"sku":"SKU0","fn_id":"0","availability":"available","addon_skus":"SKU1"},
                                  {"sku":"SKU1","fn_id":"1","availability":"available","checkout_addon":True}]
        self.draft["redirects"] = [{"old":"/legacy.html","new":"/products/flower-1/"}]
        self.publish(2)
        lines = [{"sku":"SKU1","quantity":500}]
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=-1,stock_status='untracked' WHERE sku='SKU1'")
            orders.validate_stock(db, lines)
            db.execute("UPDATE catalog SET disabled=1 WHERE sku='SKU1'")
            with self.assertRaises(orders.CheckoutConflict):
                orders.validate_stock(db, lines)
        public = self.client.get("/storefront.json").json()
        self.assertEqual(len(public["products"]), 1)
        self.assertEqual(public["products"][0]["addon_products"], [])
        self.assertEqual(public["checkout_addon_products"], [])
        for path in ("/sitemap.xml","/catalog/","/sitemap/","/products/flower-0/"):
            self.assertNotIn("products/flower-1/", self.client.get(path).text)
        for path in ("/products/flower-1/","/legacy.html"):
            r = self.client.get(path + "?src=old", follow_redirects=False)
            self.assertEqual(r.status_code, 307)
            self.assertTrue(r.headers["location"].endswith("catalog/?src=old"))
            self.assertIn("no-store", r.headers["cache-control"])
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET disabled=0,stock_status='out-of-stock' WHERE sku='SKU1'")
            with self.assertRaises(orders.CheckoutConflict):
                orders.validate_stock(db, lines)
            db.execute("UPDATE catalog SET stock_status='untracked' WHERE sku='SKU1'")
        self.assertEqual(len(self.client.get("/storefront.json").json()["products"]), 2)
        self.assertIn("Add to cart", self.client.get("/products/flower-1/").text)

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
        home = self.client.get("/").text
        self.assertIn(path.lstrip("/") + "?width=320", home)
        self.assertIn(path + "?width=640", home)
        self.assertIn('bloom.webp" width="1877" height="838"', home)
        for asset in ("site.css", "theme.css", "cart.js"):
            self.assertIn(asset + "?v=", home)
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

    def test_sitemap_changes_and_social(self):
        from io import BytesIO
        from xml.etree import ElementTree
        from PIL import Image
        from app import storefront

        def upload(color):
            buf = BytesIO()
            Image.new("RGB", (640, 480), color).save(buf, format="PNG")
            return storefront.upload(self.main, buf.getvalue())["photo"]

        def sitemap():
            root = ElementTree.fromstring(self.client.get("/sitemap.xml").content)
            return {node.findtext("{*}loc").removeprefix(self.origin): node for node in root}

        main, extra = upload("red"), upload("blue")
        self.draft["shop"].update(logo=extra, instagram="https://www.instagram.com/example/")
        self.draft["products"] = [{"sku":"SKU0", "fn_id":"0", "photo":main,
                                   "gallery":[{"photo":extra}, {"photo":main}]},
                                  {"sku":"SKU1", "fn_id":"1"}]
        with patch.object(self.main, "now_iso", return_value="2026-10-01T00:00:00+00:00"):
            self.publish(2)
        path, other = "/products/flower-0/", "/products/flower-1/"
        before = sitemap()
        photos = before[path].findall("{*}image/{*}loc")
        self.assertEqual([n.text for n in photos], [self.origin+"/assets/"+p for p in (main, extra)])
        for n in photos:
            self.assertEqual(self.client.get(n.text).status_code, 200)
        report = audit(self.origin, lambda url, method="GET": self.client.request(method, url))
        self.assertEqual(report["images"], 2)
        self.assertEqual(report["sitemap_pages"], len(before))
        self.assertEqual(report["errors"], [])
        self.assertNotIn("/checkout/", before)
        self.assertNotIn("_modified", self.client.get("/storefront.json").json())
        html = self.client.get(path).text
        self.assertIn(f'name="twitter:image" content="{photos[0].text}"', html)
        self.assertNotIn('name="twitter:', self.api("GET", "/preview"+path).text)
        self.draft["products"][0]["description"] = "New flowers"
        self.api("PUT", body={"revision":3,"draft":self.draft})
        self.api("POST", "/publish", {"revision":4})
        after = sitemap()
        self.assertTrue(before[path].findtext("{*}lastmod").startswith("2026-10-01"))
        self.assertNotEqual(before[path].findtext("{*}lastmod"), after[path].findtext("{*}lastmod"))
        self.assertEqual(before[other].findtext("{*}lastmod"), after[other].findtext("{*}lastmod"))
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=0 WHERE sku='SKU1'")
        self.assertIsNone(sitemap()[other].find("{*}lastmod"))

    def test_linked_shop_and_page_schema(self):
        import re
        import json
        self.draft["locations"] = [{"name":"West Point", "city":"West Point", "region":"VA",
                                     "address":"1 Main", "zip":"23181"}]
        self.draft["areas"] = [{"name":"Ashland", "region":"VA"}]
        self.publish(49)
        def schema(path):
            body = self.client.get(path).text
            return [json.loads(v) for v in re.findall(r'<script type="application/ld\+json">(.*?)</script>', body)]
        site, business, branch = schema("/")[0]["@graph"]
        self.assertEqual(site["publisher"]["@id"], business["@id"])
        self.assertEqual(branch["branchOf"], site["publisher"])
        self.assertNotIn("openingHours", branch)
        self.assertEqual(branch["@id"], schema("/locations/west-point/")[0]["@id"])
        service = schema("/delivery/ashland/")[0]
        self.assertEqual(service["@type"], "Service")
        self.assertEqual(service["provider"], site["publisher"])
        listing, crumbs = schema("/catalog/?page=2")
        self.assertEqual(listing["url"], crumbs["itemListElement"][-1]["item"])
        self.assertEqual([i["position"] for i in listing["mainEntity"]["itemListElement"]], [49])
        self.assertEqual(schema("/catalog/?q=flowers"), [])
        report = audit(self.origin, lambda url, method="GET": self.client.request(method, url))
        self.assertIn("/catalog/?page=2", report["pages"])
        self.assertEqual(report["errors"], [])

    def test_draft_review_compares_real_snippets_and_keeps_manual_copy(self):
        import html
        self.draft["areas"] = [{"name":town, "region":"VA",
            "description":f"Call the shop to schedule a delivery in {town} before the service begins."}
            for town in ("Ashland", "Aylett")]
        self.draft["products"] = [{"sku":"SKU0", "fn_id":"0", "listed":False},
                                  {"sku":"SKU1", "fn_id":"1", "seo_title":"Handpicked roses"}]
        self.publish(2)
        self.draft["products"][1]["seo_title"] = "Roses & lilies by hand"
        self.draft["areas"].append({"name":"A particularly long facility name and medical center", "kind":"facility"})
        self.api("PUT", body={"revision":3,"draft":self.draft})
        report = self.api("GET", "/check").json()
        self.assertEqual(report["revision"], 4)
        self.assertEqual(report["issues"], [])
        rows = {r["path"]:r for r in report["review"]}
        self.assertNotIn("/products/flower-0/", rows)
        product = rows["/products/flower-1/"]
        self.assertEqual(product["status"], "Changed")
        self.assertEqual(product["index"], 1)
        self.assertEqual(product["published"]["title"], "Handpicked roses")
        self.assertEqual(product["snippet"]["title"], "Roses & lilies by hand")
        self.assertIn("<title>"+html.escape(product["snippet"]["title"])+"</title>",
                      self.api("GET","/preview"+product["path"]).text)
        self.assertIn("apart from the destination", " ".join(rows["/delivery/aylett/"]["messages"]))
        long = next(row for path, row in rows.items() if "facility" in path)
        self.assertIn("medical center", long["snippet"]["title"])
        self.assertNotIn(" | Sample", long["snippet"]["title"])
        self.assertNotIn("review", self.client.get("/storefront.json").json())
        self.api("POST", "/publish", {"revision":4})
        self.assertIn("Roses &amp; lilies by hand", self.client.get(product["path"]).text)
        self.draft["products"][1]["listed"] = False
        self.api("PUT", body={"revision":5,"draft":self.draft})
        removed = next(r for r in self.api("GET","/check").json()["review"] if r["path"] == product["path"])
        self.assertEqual(removed["status"], "Removed")
        self.assertIn("old links", removed["messages"][0])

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
