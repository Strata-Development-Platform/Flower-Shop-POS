"""Signed-in editing and safe publication on a disposable POS."""
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from io import BytesIO
from pathlib import Path
import json
import os
import re
from xml.etree import ElementTree
from unittest.mock import Mock, patch
import unittest
from PIL import Image

import test_locations


class StorefrontTest(unittest.TestCase):
    def setUp(self):
        fixture = test_locations.LocationTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.fixture, self.main, self.admin = fixture, fixture.main, fixture.owner
        self.enterContext(patch.object(self.main, 'CARDPOINTE_CONFIG', Path(self.main.DB).with_name('cardpointe')))
        self.main.cardpointe_settings.save(self.main.CARDPOINTE_CONFIG, 'production', {
            'site':'example','merchant_id':'123','username':'fixture','password':'fixture-only'})
        self.guest = fixture.client()
        self.base = "/api/admin/storefront"

    def api(self, verb, suffix="", body=None, *, status=200, client=None):
        response = (client or self.admin).request(verb, self.base + suffix, json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response

    def test_bloom_saved_preview_search_and_theme_asset_stay_private(self):
        with patch.dict(os.environ, {"POS_STOREFRONT_DESIGN": "virginia-heritage"}):
            with closing(self.main.get_rw()) as db, db:
                db.executemany("INSERT INTO catalog(fn_id,sku,name,price,cost,category) VALUES(?,?,?,10,2,'')",
                               [("1", "KW1", "Pink Roses"), ("2", "KW2", "White Lilies")])
            draft = {"shop": {"name": "Sample", "heritage_layout": "bloom", "bloom_heading": "Fresh today"},
                     "products": [{"sku": "KW1", "fn_id": "1"}, {"sku": "KW2", "fn_id": "2"}]}
            saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()
            self.assertFalse(saved["has_published"])
            self.assertEqual(saved["design"], "Virginia Heritage")
            self.assertIn("Fresh today", self.api("GET", "/preview/").text)
            result = self.api("GET", "/preview/catalog/?q=ROSES+kw1").text
            self.assertIn("Pink Roses", result)
            self.assertNotIn("White Lilies", result)
            self.assertNotIn("cart.js", result)
            self.assertIn("White Lilies", self.api("GET", "/preview/catalog/").text)
            image = self.admin.get(self.base + "/preview/assets/theme/bloom.webp")
            self.assertEqual(image.headers["content-type"], "image/webp")
            self.assertEqual(self.guest.get("/assets/theme/bloom.webp").status_code, 404)
            self.api("GET", "/preview/checkout/", status=404)

    def test_large_migration_gallery_and_old_links(self):
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC":"1", "POS_STOREFRONT_DESIGN":"virginia-heritage"}):
            with closing(self.main.get_rw()) as db, db:
                db.executemany("INSERT INTO catalog(fn_id,sku,name,price,cost,category) VALUES(?,?,?,10,2,'')",
                               [(str(i), str(i), f"Flower {i}") for i in range(491)])
            image = BytesIO()
            Image.new("RGB", (12, 12), "pink").save(image, format="PNG")
            photo = self.admin.post(self.base + "/photos", content=image.getvalue()).json()["photo"]
            draft = {"shop":{"name":"Test", "phone":"123", "website_url":"https://example.test"},
                     "products":[{"sku":str(i), "fn_id":str(i), "description":"Rose " * 400} for i in range(491)],
                     "areas":[{"name":f"Town {i}"} for i in range(88)],
                     "pages":[{"title":"Weddings", "gallery":[
                         {"photo":photo, "photo_alt":"A & B", "caption":"<roses>"} for _ in range(59)]}],
                     "redirects":[{"old":f"/flower-{i}.html", "new":f"/products/flower-{i}/"} for i in range(491)]
                                 + [{"old":"/checkout/cart/", "new":"/checkout/"}]}
            self.api("PUT", body={"revision":0,"draft":draft})
            html = self.api("GET", "/preview/pages/weddings/").text
            self.assertEqual(html.count("<figure>"), 59)
            self.assertIn("&lt;roses&gt;", html)
            self.assertIn('alt="A &amp; B"', html)
            self.assertEqual(self.guest.get("/assets/" + photo).status_code, 404)
            self.api("POST", "/publish", {"revision":1})
            self.api("POST", "/activation", {"revision":2,"enabled":True})
            self.assertEqual(self.guest.get("/assets/" + photo).status_code, 200)
            self.assertIn("page-gallery", self.guest.get("/pages/weddings/").text)
            for old, new in [("/checkout/cart/", "/checkout/"), ("/flower-490.html", "/products/flower-490/")]:
                response = self.guest.get(old, follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.url.path, new)
            draft["redirects"][-1]["new"] = "/catalog/"
            self.api("PUT", body={"revision":3,"draft":draft})
            self.api("POST", "/publish", {"revision":4}, status=400)
            draft["pages"][0]["gallery"][0]["photo"] = "../private.jpg"
            self.api("PUT", body={"revision":4,"draft":draft}, status=400)

    def test_full_catalog_retains_product_galleries_and_only_serves_listed_photos(self):
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1", "POS_STOREFRONT_DESIGN": "virginia-heritage"}):
            with closing(self.main.get_rw()) as db, db:
                db.executemany("INSERT INTO catalog(fn_id,sku,name,price,disabled) VALUES(?,?,?,10,?)",
                               [(str(i), f"S{i}", f"Rose {i}", int(i >= 494)) for i in range(2200)])
            photos = []
            for color in ("red", "pink", "blue", "white"):
                image = BytesIO()
                Image.new("RGB", (12, 12), color).save(image, format="PNG")
                photos.append(self.admin.post(self.base + "/photos", content=image.getvalue()).json()["photo"])
            draft = {"shop": {"name": "Shop", "phone": "123", "website_url": "https://example.test"},
                     "products": [{"sku": f"S{i}", "fn_id": str(i), "listed": i < 494} for i in range(2200)]}
            draft["products"][0].update(photo=photos[0], gallery=[
                {"photo": photos[1], "caption": "<side>", "photo_alt": "Pink & red"},
                {"photo": photos[2]}])
            draft["products"][-1]["gallery"] = [{"photo": photos[3]}]
            saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()["draft"]["products"]
            self.assertEqual(len(saved), 2200)
            self.assertEqual(saved[-1]["gallery"][0]["photo"], photos[3])
            preview = self.api("GET", "/preview/products/rose-0/").text
            self.assertIn("&lt;side&gt;", preview)
            self.assertIn('alt="Pink &amp; red"', preview)
            self.assertLess(preview.index(photos[1]), preview.index(photos[2]))
            self.assertEqual(self.guest.get("/assets/" + photos[1]).status_code, 404)
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            self.assertIn(photos[2], self.guest.get("/products/rose-0/").text)
            self.assertEqual(self.guest.get("/assets/" + photos[1]).status_code, 200)
            self.assertEqual(self.guest.get("/assets/" + photos[3]).status_code, 404)
            draft["products"][0]["gallery"][0]["photo"] = "../private.jpg"
            self.api("PUT", body={"revision": 3, "draft": draft}, status=400)

    def insert_products(self):
        with closing(self.main.get_rw()) as db, db:
            db.executemany("INSERT INTO catalog(fn_id,sku,name,price,cost,category) VALUES(?,?,?,?,?,?)", [
                ("public-internal-reference", "VASE", "Garden vase", 55.25, 13.75, "Signature"),
                ("secret-internal-reference", "PRIVATE", "In-store only", 42, 8.25, "Staff products"),
            ])

    def test_permanent_staff_exclusion_and_verified_domain(self):
        for client in (self.guest, self.admin):
            for verb in ("GET", "HEAD"):
                self.assertIn("noindex", client.request(verb, "/").headers["X-Robots-Tag"])
        self.enterContext(patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1",
            "POS_STOREFRONT_DESIGN": "virginia-heritage"}))
        draft = {"shop": {"name": "Shop", "phone": "5551234", "website_url": "https://old.example.test",
                          "heritage_layout": "bloom", "footer_link_1": "admin", "delivery": "Local delivery",
                          "about_html": '<p><a href="/POS/?debug=1">Staff</a>Visit us</p>'},
                 "redirects": [{"old": "/old.html", "new": "/catalog/"}]}
        self.api("PUT", body={"revision": 0, "draft": draft})
        self.api("POST", "/publish", {"revision": 1})
        self.api("POST", "/activation", {"revision": 2, "enabled": True})
        origin = "https://flowers.example.test"
        self.enterContext(patch.dict(os.environ, {"POS_STOREFRONT_ORIGIN": origin,
            "POS_STOREFRONT_ALIASES": "alias.example.test,old.example.test",
            "POS_STOREFRONT_GOOGLE_VERIFICATION": "site_token"}))
        for client in (self.guest, self.admin):
            for verb in ("GET", "HEAD"):
                for path in ("/pos", "/pos/", "/POS", "/pos/a?x=1", "/pos?x=1", "/login", "/register",
                             "/delivery-log", "/timeclock", "/timeclock/", "/customer/account/", "/api/admin/storefront", "/print/1/receipt", "/api/orders", "/static/index.html",
                             "/?register-ticket=1", "/?register-workflow=1", "/?notification=1",
                             "/checkout/", "/storefront.json", "/api/admin/storefront/preview/"):
                    result = client.request(verb, path)
                    self.assertEqual(result.headers.get("X-Robots-Tag"), "noindex, nofollow", (verb, path))
                    self.assertNotIn('rel="canonical"', result.text)
        self.assertIn('name="robots" content="noindex, nofollow"', self.admin.get("/pos").text)
        self.assertIn('name="robots" content="noindex, nofollow"', self.guest.get("/login").text)
        self.assertIn("site_token", self.guest.get("/").text)
        self.assertNotIn("site_token", self.api("GET", "/preview/").text)
        self.assertIn(origin + "/sitemap.xml", self.guest.get("/robots.txt").text)
        self.assertNotIn("Disallow: /checkout/", self.guest.get("/robots.txt").text)
        sitemap = ElementTree.fromstring(self.guest.get("/sitemap.xml").content)
        urls = [node.text for node in sitemap.findall(".//{*}loc")]
        self.assertIn(origin + "/", urls)
        self.assertIn(origin + "/policies/delivery/", urls)
        descriptions = set()
        self.assertEqual(len(urls), len(set(urls)))
        for url in urls:
            self.assertTrue(url.startswith(origin + "/"))
            page = self.guest.get(url)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn("X-Robots-Tag", page.headers)
            self.assertIn(f'rel="canonical" href="{url}"', page.text)
            self.assertNotIn('href="/pos"', page.text)
            self.assertNotIn("/POS/?debug=1", page.text)
            self.assertNotIn("old.example.test", page.text)
            descriptions.add(re.search(r'<meta name="description" content="(.*?)"', page.text)[1])
        self.assertEqual(len(descriptions), len(urls))
        alias = "https://alias.example.test"
        for path in ("/old.html", "/catalog", "/catalog/"):
            result = self.guest.get(alias + path + "?ref=mail")
            self.assertEqual(result.status_code, 308)
            self.assertEqual(result.headers["location"], origin + "/catalog/?ref=mail")
        self.assertEqual(self.guest.get(alias + "/pos").headers["location"], "/login?next=/pos")
        self.assertEqual(self.guest.get(alias + "/checkout/").status_code, 200)
        self.assertEqual(self.guest.get(alias + "/missing").status_code, 404)
        self.assertIn(origin, self.api("GET", "/check").json()["issues"][0])
        self.api("POST", "/publish", {"revision": 3}, status=400)

    def test_address_only_update_preserves_unpublished_edits_and_legacy_links(self):
        self.enterContext(patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}))
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES(?,?,?,?)",
                       ("shop_website", "https://new.example.test", "Shop website", "text"))
        draft = {"shop": {"name": "Original", "phone": "5551234", "website_url": "https://old.example.test"},
                 "redirects": [{"old": "/old.html", "new": "/catalog/"}]}
        self.api("PUT", body={"revision": 0, "draft": draft})
        self.api("POST", "/publish", {"revision": 1})
        self.api("POST", "/activation", {"revision": 2, "enabled": True})
        draft["shop"]["name"] = "Pending edits"
        draft["redirects"][0]["new"] = "/products/missing/"
        model = self.api("PUT", body={"revision": 3, "draft": draft}).json()
        self.assertTrue(self.api("GET", "/check").json()["issues"])
        body = {"revision": 4, "target": model["address_target"]}
        self.api("POST", "/address", body, client=self.guest, status=403)
        self.api("POST", "/address", dict(body, target="https://untrusted.example.test"), status=400)
        updated = self.api("POST", "/address", body).json()
        self.api("POST", "/address", body, status=409)
        self.assertEqual(updated["published_origin"], "https://new.example.test")
        self.assertEqual(updated["draft"]["shop"]["name"], "Pending edits")
        self.assertEqual(updated["draft"]["shop"]["website_url"], updated["published_origin"])
        self.assertEqual(updated["published_at"], model["published_at"])
        self.assertTrue(updated["live_enabled"])
        self.assertIn("Original", self.guest.get("/").text)
        self.assertEqual(self.guest.get("/old.html").headers["location"], "catalog/")
        self.assertIn("https://new.example.test/catalog/", self.guest.get("/sitemap.xml").text)
        self.assertIn("https://new.example.test/sitemap.xml", self.guest.get("/robots.txt").text)

    def test_product_search_details_images_and_call_only_checkout(self):
        from app import storefront_orders
        self.insert_products()
        self.enterContext(patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}))
        upload = BytesIO()
        Image.new("RGB", (1200, 900), "pink").save(upload, format="PNG")
        photo = self.admin.post(self.base + "/photos", content=upload.getvalue()).json()["photo"]
        draft = {"shop": {"name": "Shop", "phone": "5551234", "website_url": "https://flowers.example.test",
                          "intro": "Welcome to our shop."},
                 "products": [{"sku": "VASE", "fn_id": "public-internal-reference",
                               "availability": "available", "photo": photo,
                               "sizes": [{"name": "Standard", "price": "55.25"}, {"name": "Deluxe", "price": "75"}]},
                              {"sku": "PRIVATE", "fn_id": "secret-internal-reference", "availability": "call-only",
                               "checkout_addon": True, "seo_description": "Call our shop."}]}
        self.api("PUT", body={"revision": 0, "draft": draft})
        self.api("POST", "/publish", {"revision": 1})
        self.api("POST", "/activation", {"revision": 2, "enabled": True})
        html = self.guest.get("/products/garden-vase/").text
        self.assertIn('aria-label="Breadcrumb"', html)
        self.assertIn("Standard, Deluxe", html)
        schema = [json.loads(entry) for entry in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html)]
        self.assertEqual([row["price"] for row in schema[0]["offers"]], ["55.25", "75.00"])
        self.assertEqual(schema[1]["itemListElement"][-2]["name"], "Signature")
        catalog = self.guest.get("/catalog/").text
        self.assertNotIn('name="description" content="Welcome to our shop."', catalog)
        for width in (320, 640):
            self.assertIn(f"?width={width} {width}w", catalog)
            thumb = self.guest.get(f"/assets/{photo}?width={width}")
            self.assertEqual(thumb.headers["content-type"], "image/webp")
            self.assertEqual(Image.open(BytesIO(thumb.content)).size, (width, width * 3 // 4))
        self.assertEqual(self.guest.get(f"/assets/{photo}?width=9999").headers["content-type"], "image/png")
        call = self.guest.get("/products/in-store-only/").text
        self.assertIn('name="description" content="Call our shop."', call)
        self.assertNotIn("data-storefront-add", call)
        self.assertNotIn('"offers"', call)
        data = self.guest.get("/storefront.json").json()
        self.assertEqual(data["checkout_addon_products"], [])
        with self.assertRaises(storefront_orders.CheckoutConflict):
            storefront_orders.catalog_lines([("in-store-only", -1, "", 1, 4200)], data)

    def test_website_editor_uses_pos_stock(self):
        self.insert_products()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=3,stock_status='in-stock' WHERE sku='VASE'")
        result = self.api("PUT", body={"revision":0,"draft":{"products":[{"sku":"VASE","fn_id":"public-internal-reference","listed":False}]}}).json()
        self.assertEqual(result["catalog"][0]["stock_quantity"], 3)
        self.assertEqual(result["catalog"][0]["stock_status"], "in-stock")
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=-1 WHERE sku='VASE'")
        self.assertEqual(self.api("GET").json()["catalog"][0]["stock_quantity"], -1)

    def test_website_editor_edits_the_shared_pos_product_and_rejects_stale_values(self):
        self.insert_products()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=4,stock_status='in-stock' WHERE sku='VASE'")
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("PUT", body={"revision":0,"draft":{"shop":{"name":"Shop","phone":"8045550101","website_url":"https://shop.example.test"},
                "products":[{"sku":"VASE","fn_id":"public-internal-reference","description":"Hand arranged","availability":"available"}]}})
            self.api("POST", "/publish", {"revision":1})
            self.api("POST", "/activation", {"revision":2,"enabled":True})
            item = self.api("GET").json()["catalog"][0]
            expected = {key:item[key] for key in ("fn_id","sku","name","cost","category","stock_status","stock_quantity")}
            expected["price"] = item["raw_price"]
            body = {**expected, "original_sku":item["sku"], "original_fn_id":item["fn_id"],
                    "expected_product":expected, "name":"Garden bouquet", "price":"65.00", "stock_quantity":-1}
            path = f'/api/catalog/products/{item["id"]}'
            result = self.admin.put(path, json=body)
            self.assertEqual(result.status_code, 200, result.text)
            public = self.guest.get('/storefront.json').json()['products'][0]
            self.assertEqual(public["price_cents"], 6500)
            self.assertEqual(public["title"], "Garden bouquet")
            self.assertEqual(public["description"], "Hand arranged")
            with closing(self.main.get_db()) as db:
                row = db.execute("SELECT name,price,stock_quantity,cost FROM catalog WHERE sku='VASE'").fetchone()
                self.assertEqual(tuple(row), ("Garden bouquet", 65, -1, 13.75))
            stale = self.admin.put(path, json={**body, "price":"99"})
            self.assertEqual(stale.status_code, 409)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT price FROM catalog WHERE sku='VASE'").fetchone()[0], 65)

    def test_pos_catalog_shares_hidden_product_details_and_size_options(self):
        self.insert_products()
        image = BytesIO()
        Image.new("RGB", (12, 12), "pink").save(image, format="PNG")
        photo = self.admin.post(self.base + "/photos", content=image.getvalue()).json()["photo"]
        draft = {"collections":[{"id":"flowers", "name":"Flowers"}, {"id":"roses", "name":"Roses", "parent_id":"flowers"}],
                 "products":[{"sku":"VASE", "fn_id":"public-internal-reference", "listed":False,
                              "description":"Fresh flowers", "photo":photo, "category_ids":["flowers","roses"],
                              "sizes":[{"name":"Deluxe", "price":"75.00"}]}]}
        self.api("PUT", body={"revision":0, "draft":draft})
        result = self.admin.get('/api/catalog?page=1&q=VASE').json()['rows'][0]
        self.assertEqual(result['sku'], 'VASE')
        self.assertEqual(result['details']['description'], 'Fresh flowers')
        self.assertEqual(result['details']['photo'], photo)
        self.assertEqual(result['details']['sizes'], [{'name':'Deluxe', 'price':'75.00'}])
        self.assertEqual(result['details']['categories'], ['Flowers', 'Roses'])
        self.assertFalse(result['details']['listed'])
        self.assertEqual(self.admin.get('/api/catalog?q=VASE').json()[0]['details'], result['details'])
        self.assertNotIn('details', self.admin.get('/api/catalog?page=1&q=PRIVATE').json()['rows'][0])
        update = self.admin.put(f"/api/catalog/products/{result['id']}", json={
            'sku':'VASE-NEW', 'name':'Garden vase', 'price':'55.25', 'original_sku':'VASE',
            'original_fn_id':'public-internal-reference'})
        self.assertEqual(update.status_code, 200, update.text)
        renamed = self.admin.get('/api/catalog?page=1&q=VASE-NEW').json()['rows'][0]
        self.assertEqual(renamed['details'], result['details'])
        self.assertEqual(self.api('GET').json()['draft']['products'][0]['sku'], 'VASE-NEW')

    def test_disabled_product_bucket_preserves_details_and_disables_storefront(self):
        self.insert_products()
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC":"1"}):
            self.api("PUT", body={"revision":0,"draft":{"shop":{"name":"Shop","phone":"8045550101","website_url":"https://shop.example.test"},
                "products":[{"sku":"VASE","fn_id":"public-internal-reference","description":"Fresh flowers","availability":"available"}]}})
            self.api("POST", "/publish", {"revision":1})
            self.api("POST", "/activation", {"revision":2,"enabled":True})
            item = self.admin.get('/api/catalog?page=1&q=VASE').json()['rows'][0]
            identity = {key:item[key] for key in ('id','sku','fn_id')}
            self.assertEqual(self.admin.post('/api/catalog/status',json={'products':[identity], 'disabled':True}).status_code,200)
            self.assertEqual(self.admin.get('/api/catalog?page=1&q=VASE').json()['total'],0)
            archived = self.admin.get('/api/catalog?page=1&q=VASE&bucket=disabled').json()['rows'][0]
            self.assertEqual(archived['details']['description'], 'Fresh flowers')
            self.assertEqual(self.guest.get('/storefront.json').json()['products'][0]['availability'], 'sold-out')
            changed = self.admin.put(f"/api/catalog/products/{item['id']}",json={'sku':'VASE','name':'Garden vase',
                'price':'60','original_sku':'VASE','original_fn_id':'public-internal-reference'})
            self.assertEqual(changed.status_code,200,changed.text)
            self.assertEqual(self.guest.get('/storefront.json').json()['products'][0]['availability'], 'sold-out')
            self.assertEqual(self.admin.post('/api/catalog/status',json={'products':[identity], 'disabled':False}).status_code,200)
            self.assertEqual(self.admin.get('/api/catalog?page=1&q=VASE').json()['total'],1)
            self.assertEqual(self.guest.get('/storefront.json').json()['products'][0]['availability'], 'available')
            self.assertEqual(self.admin.post('/api/catalog/status',json={'products':[identity], 'disabled':False}).status_code,409)

    def test_pos_catalog_preserves_legacy_category_names(self):
        self.insert_products()
        draft = {"products":[{"sku":"VASE", "fn_id":"public-internal-reference", "listed":False,
                              "collection":"Roses", "additional_collections":"Flowers\nSympathy"}]}
        self.api("PUT", body={"revision":0, "draft":draft})
        details = self.admin.get('/api/catalog?page=1&q=VASE').json()['rows'][0]['details']
        self.assertEqual(details['categories'], ['Roses', 'Flowers', 'Sympathy'])

    def test_public_stock_tracks_live_holds_and_releases(self):
        from app import inventory_reservations
        self.insert_products()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=1,stock_status='in-stock' WHERE sku='VASE'")
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("PUT", body={"revision":0,"draft":{"shop":{"name":"Shop","phone":"8045550101","website_url":"https://shop.example.test"},
                "products":[{"sku":"VASE","fn_id":"public-internal-reference","availability":"available"}]}})
            self.api("POST", "/publish", {"revision":1})
            self.api("POST", "/activation", {"revision":2,"enabled":True})
            def availability():
                return self.guest.get('/storefront.json').json()['products'][0]['availability']
            self.assertEqual(availability(), 'available')
            with closing(self.main.get_rw()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                inventory_reservations.reserve(db, 'test-hold', {'VASE':1})
            self.assertEqual(availability(), 'sold-out')
            self.assertNotIn('Add to cart', self.guest.get('/products/garden-vase/').text)
            with closing(self.main.get_rw()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                inventory_reservations.settle(db, 'test-hold', 'release')
            self.assertEqual(availability(), 'available')
            self.assertIn('Add to cart', self.guest.get('/products/garden-vase/').text)

    def test_sandbox_storefront_posts_once_without_live_stock_or_production(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        self.insert_products()
        other, _, _ = self.fixture.add_staff('other-store', [(self.fixture.branch,'sales'),(self.fixture.branch,'approve_refunds')])
        approver, _, _ = self.fixture.add_staff("refund-seller", [(1,"sales"),(1,"approve_refunds")])
        cashier, worker, _ = self.fixture.add_staff('web-test', [(1, 'sales')])
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=2,stock_status='in-stock' WHERE sku='VASE'")
            db.execute("UPDATE cardpointe_environment SET mode='uat'")
        gateway=Mock(merchant_id='123',base='https://example-uat.cardconnect.com/cardconnect/rest/')
        gateway.authorize.return_value={'merchid':'123','retref':'123456789012'}
        gateway.inquire.side_effect=lambda ref:{'merchid':'123','retref':ref,'respstat':'A',
            'orderid':gateway.authorize.call_args.kwargs['order_id'],
            'amount':f"{gateway.authorize.call_args.kwargs['cents']/100:.2f}",'setlstat':'Queued for Capture'}
        env={'POS_STOREFRONT_PUBLIC':'1'}
        with TemporaryDirectory() as tmp, patch.dict(os.environ,env), \
             patch.object(self.main,'CARDPOINTE_CONFIG',Path(tmp)/'gateway'), \
             patch.object(self.main.cardpointe,'CardPointe',return_value=gateway) as factory, \
             patch.object(self.main,'production_gateway',side_effect=AssertionError('live gateway')):
            self.api('PUT',body={'revision':0,'draft':{'shop':{'name':'Shop','phone':'8045550101','website_url':'https://shop.example.test'},
                'products':[{'sku':'VASE','fn_id':'public-internal-reference','availability':'available'}]}})
            self.api('POST','/publish',{'revision':1})
            self.api('POST','/activation',{'revision':2,'enabled':True})
            path='/checkout/payment/'
            self.assertFalse(self.guest.get(path+'context').json()['enabled'])
            credentials=dict(site='example-uat',merchant_id='123',username='fixture',password='fixture-only')
            self.main.cardpointe_settings.save(self.main.CARDPOINTE_CONFIG,'uat',credentials)
            context=self.guest.get(path+'context').json()
            self.assertTrue(context['enabled'] and context['sandbox'] and context['locations'])
            self.assertIn('frame-src https://example-uat.cardconnect.com',
                          self.guest.get('/checkout/').headers['content-security-policy'])
            tomorrow=(datetime.now(ZoneInfo('America/New_York')).date()+timedelta(days=1)).isoformat()
            cart={'items':[{'product':'garden-vase','size':-1,'variant':'','quantity':1,'unit_cents':5525}],
                'name':'Website Test','email':'buyer@example.test','phone':'8045550182',
                'billing_address':'19 Garden Lane, Sample VA 23181','billing_street':'19 Garden Lane',
                'billing_city':'Sample','billing_state':'VA','billing_postal':'23181',
                'fulfillment':'pickup','date':tomorrow,'time':'12:00'}
            def post(action,body):
                return self.guest.post(path+action,json=body,headers={'Origin':'https://pos.example.test'})
            cart['location_id']='1'
            quote=post('quote',cart).json()
            self.assertTrue(quote['sandbox'],quote)
            identity={k:quote[k] for k in ('request_key','secret')}
            payload=dict(identity,token='9000000000000000',expiry='1230')
            with patch.object(self.main,'cardpointe_sandbox_ledger_enabled',return_value=False), \
                 patch.object(self.main,'cardpointe_production_enabled',return_value=True), \
                 patch.object(self.main,'cardpointe_storefront_enabled',return_value=True):
                self.assertEqual(post('submit',payload).status_code,409)
                gateway.authorize.assert_not_called()
            result=post('submit',payload)
            self.assertEqual(result.status_code,200,result.text)
            data=result.json()
            self.assertTrue(data['sandbox'])
            self.assertEqual(data['status'],'awaiting_acceptance')
            self.assertEqual(gateway.authorize.call_args.kwargs['billing'],{
                'name':'Website Test','address':'19 Garden Lane','city':'Sample',
                'region':'VA','postal':'23181','country':'US'})
            self.assertEqual(post('submit',payload).json(),data)
            url='/api/web-orders/card/'+quote['request_key']
            self.assertEqual(self.admin.get('/api/web-orders?alerts=true').json()['rows'][0]['status'],'pending')
            with closing(self.main.get_db()) as db:
                self.assertFalse(db.execute("SELECT 1 FROM checkout_requests WHERE request_key=?",(quote['request_key'],)).fetchone())
            self.assertFalse(other.get('/api/web-orders?alerts=true').json()['rows'])
            self.assertEqual(other.post(url,json={'action':'accept'}).status_code,404)
            self.assertEqual(cashier.post(url,json={'action':'reject','reason':'No stock'}).status_code,403)
            accepted=self.admin.post(url,json={'action':'accept'})
            self.assertEqual(accepted.status_code,200,accepted.text)
            self.assertEqual(self.admin.post(url,json={'action':'accept'}).json(),accepted.json())
            data=post('status',identity).json()
            self.assertEqual(data['status'],'posted')
            self.assertEqual(data['confirmation']['amount_cents'],quote['amount_cents'])
            self.assertTrue(data['confirmation']['order_number'])
            self.assertEqual(post('submit',payload).json(),data)
            self.assertEqual(post('status',identity).json(),data)
            factory.assert_called_with(**credentials)
            gateway.authorize.assert_called_once()
            self.assertTrue(gateway.authorize.call_args.kwargs['ecommerce'])
            gateway.inquire.assert_called_once()
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='VASE'").fetchone()[0],2)
                self.assertEqual(db.execute("SELECT count(*) FROM inventory_reservations WHERE request_key=?",('card:'+quote['request_key'],)).fetchone()[0],0)
                self.assertEqual(tuple(db.execute("SELECT environment,status FROM gateway_payment_attempts WHERE checkout_key=?",(quote['request_key'],)).fetchone()),('uat','posted'))
                self.assertTrue(self.main.cardpointe_sandbox_cleanup.blockers(db))

            # A settled delivery can be rejected without a ticket. A lost return
            # response must be recovered by inquiry, never a second refund.
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE locations SET settings=? WHERE id=1",(json.dumps(dict(
                    shop_addr1="10 Garden Lane",shop_addr2="Town VA 23181",delivery_distance_enabled="1",
                    delivery_default="10",delivery_zip_enabled="1",delivery_zip_prices="23181 12.50",
                    credit_card_fee_enabled="1",credit_card_fee_rate="3")),))
            delivery=dict(cart,fulfillment="delivery",recipient="Recipient",recipient_phone="8045550102",
                          address="20 Garden Lane, Town VA 23181")
            with patch.object(self.main.delivery_routing,"driving_distances",return_value=(1000,1000)):
                q=post("quote",delivery).json()
            self.assertEqual(q.get("delivery_cents"),1250,q)
            self.assertGreater(q["fee_cents"],0)
            identity={k:q[k] for k in ("request_key","secret")}
            gateway.authorize.return_value={"merchid":"123","retref":"123456789013"}
            self.assertEqual(post("submit",dict(payload,**identity)).json()["status"],"awaiting_acceptance")
            url="/api/web-orders/card/"+q["request_key"]
            original=gateway.inquire.side_effect
            gateway.inquire.side_effect=lambda ref:{**original(ref),"setlstat":"Accepted","refundable":"Y"}
            gateway.refund.return_value={}
            gateway.inquire_order.return_value=[]
            reject={"action":"reject","reason":"Cannot deliver"}
            def request_return(username,password="staff permanent password"):
                return cashier.post(url,headers={"Origin":"https://pos.example.test"},
                    json={**reject,"approval":{"username":username,"password":password}})
            self.assertEqual(request_return("refund-seller","incorrect").status_code,403)
            self.assertEqual(request_return("other-store").status_code,403)
            self.assertEqual(request_return("web-test").status_code,403)
            gateway.refund.assert_not_called()
            result=request_return("refund-seller")
            self.assertEqual(result.status_code,409,result.text)
            gateway.refund.assert_called_once()
            self.assertFalse(cashier.get("/api/web-orders").json()["can_refund"])
            self.assertEqual(cashier.post(url,json=reject).status_code,403)
            with closing(self.main.get_db()) as db:
                audit=db.execute("SELECT old,new FROM audit_log WHERE field='web_return_approval' AND row_id=?",
                                 (q["request_key"],)).fetchone()
                self.assertTrue(audit["old"].endswith(":web-test"))
                self.assertTrue(audit["new"].endswith(":refund-seller"))
            self.assertEqual(self.admin.post(url,json={"action":"accept"}).status_code,409)
            self.assertEqual(post("status",identity).json()["status"],"refund_review")
            gateway.inquire_order.return_value=[dict(merchid="123",retref="123456789014",
                orderid=gateway.refund.call_args.kwargs["order_id"],respstat="A",setlstat="Accepted",
                amount=f"-{q['amount_cents']/100:.2f}")]
            result=approver.post(url,json=reject)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json()["reversal"],"refund")
            self.assertEqual(self.admin.post(url,json=reject).json()["status"],"rejected")
            gateway.refund.assert_called_once()
            self.assertEqual(post("status",identity).json()["status"],"rejected")
            history=self.admin.get("/api/web-orders").json()["rows"]
            rejected=next(r for r in history if r["key"]==q["request_key"])
            self.assertEqual(rejected["decision"]["reason"],"Cannot deliver")
            self.assertIsNone(rejected["decision"]["order_id"])
            self.assertTrue(rejected["decision"]["reviewer"].endswith(":web-test"))
            self.assertTrue(rejected["approver"].endswith(":refund-seller"))
            self.assertFalse(self.admin.get("/api/web-orders?alerts=true").json()["rows"])

            # Staff may review after the public route token has expired. The
            # original signed delivery fee and payment must still match.
            with patch.object(self.main.delivery_routing,"driving_distances",return_value=(1000,1000)):
                next_quote=post("quote",delivery).json()
            gateway.inquire.side_effect=original
            gateway.authorize.return_value={"merchid":"123","retref":"123456789015"}
            paid=post("submit",dict(payload,request_key=next_quote["request_key"],secret=next_quote["secret"]))
            self.assertEqual(paid.json()["status"],"awaiting_acceptance")
            # Changing the ZIP rate after payment must preserve the approved total.
            with closing(self.main.get_rw()) as db, db:
                settings=json.loads(db.execute("SELECT settings FROM locations WHERE id=1").fetchone()[0])
                settings["delivery_zip_prices"]="23181 20.00"
                db.execute("UPDATE locations SET settings=? WHERE id=1",(json.dumps(settings),))
            with patch.object(self.main.delivery_routing,"time",Mock(time=lambda:next_quote["expires"]+3600)):
                accepted=self.admin.post("/api/web-orders/card/"+next_quote["request_key"],json={"action":"accept"})
            self.assertEqual(accepted.status_code,200,accepted.text)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT delivery_charge FROM orders WHERE entity_id=?",
                    (accepted.json()["order_id"],)).fetchone()[0],12.50)
                self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?",
                    (accepted.json()["order_id"],)).fetchone()[0],1)

    def test_checkout_estimates_delivery_and_tax_with_optional_address_lookup(self):
        self.insert_products()
        settings = {"tax_rate": "6.25", "tax_delivery": "1", "delivery_distance_enabled": "1",
                    "delivery_default": "10.00", "shop_addr1": "1 Shop St", "shop_addr2": "Sample, VA 23181"}
        with closing(self.main.get_rw()) as db, db:
            db.executemany("""INSERT INTO settings(key,value,label,kind) VALUES(?,?,?,'text')
                ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                [(key, value, key) for key, value in settings.items()])
        headers = {"Origin": "https://pos.example.test"}
        item = {"product": "garden-vase", "size": -1, "variant": "", "quantity": 1, "unit_cents": 5525}
        pickup = {"fulfillment": "pickup", "location_id": 1, "items": [item]}
        delivery = {**pickup, "fulfillment": "delivery", "address": "3 Flower Lane\nUnit 4\nSample, VA 23181",
                    "recipient_fields": {"street": "3 Flower Lane", "unit": "Unit 4", "city": "Sample",
                                         "state": "VA", "postal": "23181"}}
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("PUT", body={"revision": 0, "draft": {
                "shop": {"name": "Shop", "phone": "8045550101", "website_url": "https://shop.example.test"},
                "products": [{"sku": "VASE", "fn_id": "public-internal-reference", "availability": "available"}],
            }})
            self.api("POST", "/publish", {"revision": 1})
            self.assertEqual(self.guest.post("/checkout/estimate", json=pickup, headers=headers).status_code, 403)
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            response = self.guest.post("/checkout/estimate", json=pickup, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"subtotal_cents": 5525, "delivery_cents": 0, "fee_cents": 0,
                                               "tax_cents": 345, "amount_cents": 5870})
            with patch.object(self.main.delivery_routing, "driving_distances", return_value=(3000, 3000)) as routes:
                response = self.guest.post("/checkout/estimate", json=delivery, headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                totals = response.json()
                route_token = totals.pop("delivery_route_quote")
                self.assertEqual(totals, {"subtotal_cents": 5525, "delivery_cents": 1000, "fee_cents": 0,
                                          "tax_cents": 408, "amount_cents": 6933})
                from app import storefront_payments
                tomorrow = (datetime.now(ZoneInfo("America/New_York")).date() + timedelta(days=1)).isoformat()
                order = {**delivery, "name": "Test Buyer", "email": "buyer@example.test", "phone": "8045550182",
                         "billing_address": "1 Billing Street", "billing_street": "1 Billing Street",
                         "billing_city": "Sample", "billing_state": "VA", "billing_postal": "23181",
                         "recipient": "Test Recipient",
                         "recipient_phone": "8045550183", "date": tomorrow, "delivery_route_quote": route_token}
                with patch.object(storefront_payments, "enabled", return_value=True):
                    quote = self.guest.post("/checkout/payment/quote", json=order, headers=headers)
                self.assertEqual(quote.status_code, 200, quote.text)
                self.assertEqual({key: quote.json()[key] for key in totals}, totals)
                routes.assert_called_once_with(self.main.google_api_key("routes"), "1 Shop St, Sample, VA 23181",
                                               "3 Flower Lane, Sample, VA 23181")
            with patch.object(self.main.delivery_routing, "driving_distances", return_value=(99000, 99000)):
                outside = self.guest.post("/checkout/estimate", json=delivery, headers=headers)
                self.assertEqual(outside.status_code, 400)
                self.assertIn("outside the online delivery area", outside.text)
            with patch.object(self.main.delivery_routing, "driving_distances", side_effect=self.main.delivery_routing.RouteError()):
                failed = self.guest.post("/checkout/estimate", json=delivery, headers=headers)
                self.assertEqual(failed.status_code, 400)
                self.assertIn("call the shop", failed.text)
                self.assertNotIn("order request", failed.text)
            self.assertEqual(self.guest.post("/checkout/estimate", json=delivery).status_code, 403)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM storefront_payment_sessions").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(*) FROM storefront_requests").fetchone()[0], 0)

            lookup = {"input": "3 Flower", "session": "12345678-1234-1234-1234-123456789abc"}
            with patch.object(self.main, "google_api_key", return_value=None):
                self.assertFalse(self.guest.get("/checkout/payment/context").json()["address_suggestions"])
                self.assertEqual(self.guest.post("/checkout/address/suggest", json=lookup, headers=headers).status_code, 503)
            with patch.object(self.main, "google_api_key", return_value="test-key"), \
                 patch.object(self.main.address_suggestions, "suggest", return_value=[{"id": "flower-lane", "label": "3 Flower Lane"}]):
                context = self.guest.get("/checkout/payment/context").json()
                self.assertTrue(context["address_suggestions"])
                self.assertNotIn("test-key", json.dumps(context))
                self.assertEqual(self.guest.post("/checkout/address/suggest", json=lookup).status_code, 403)
                result = self.guest.post("/checkout/address/suggest", json=lookup, headers=headers)
                self.assertEqual(result.json(), [{"id": "flower-lane", "label": "3 Flower Lane"}])

    def test_flat_delivery_and_card_fee_use_selling_location_settings(self):
        from app import storefront_payments

        self.insert_products()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE locations SET settings=? WHERE id=1", (json.dumps({
                "tax_rate": "6.25", "tax_delivery": "1", "delivery_default": "10.00",
                "delivery_distance_enabled": "0", "delivery_zip_enabled": "0",
                "credit_card_fee_enabled": "1", "credit_card_fee_rate": "2.50", "tax_credit_card_fee": "1",
            }),))
        headers = {"Origin": "https://pos.example.test"}
        tomorrow = (datetime.now(ZoneInfo("America/New_York")).date() + timedelta(days=1)).isoformat()
        order = {"fulfillment": "delivery", "location_id": 1, "address": "3 Flower Lane, Sample VA 23181",
                 "items": [{"product": "garden-vase", "size": -1, "variant": "", "quantity": 1, "unit_cents": 5525}],
                 "name": "Test Buyer", "email": "buyer@example.test", "phone": "8045550182",
                 "billing_address": "1 Billing Street", "billing_street": "1 Billing Street",
                 "billing_city": "Sample", "billing_state": "VA", "billing_postal": "23181",
                 "recipient": "Test Recipient",
                 "recipient_phone": "8045550183", "date": tomorrow}
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}), \
             patch.object(storefront_payments, "enabled", return_value=True), \
             patch.object(self.main.delivery_routing, "driving_distances") as routes:
            self.api("PUT", body={"revision": 0, "draft": {
                "shop": {"name": "Shop", "phone": "8045550101", "website_url": "https://shop.example.test"},
                "products": [{"sku": "VASE", "fn_id": "public-internal-reference", "availability": "available"}],
            }})
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            estimate = self.guest.post("/checkout/estimate", json=order, headers=headers)
            self.assertEqual(estimate.status_code, 200, estimate.text)
            expected = {"subtotal_cents": 5525, "delivery_cents": 1000, "fee_cents": 173,
                        "tax_cents": 419, "amount_cents": 7117}
            self.assertEqual(estimate.json(), expected)
            quote = self.guest.post("/checkout/payment/quote", json=order, headers=headers)
            self.assertEqual(quote.status_code, 200, quote.text)
            self.assertEqual({key: quote.json()[key] for key in expected}, expected)
            pickup = self.guest.post("/checkout/estimate", json={**order, "fulfillment": "pickup"}, headers=headers)
            self.assertEqual(pickup.json(), {"subtotal_cents": 5525, "delivery_cents": 0, "fee_cents": 146,
                                             "tax_cents": 354, "amount_cents": 6025})
            routes.assert_not_called()

    def test_paid_website_checkout_posts_stock_once_with_simulated_gateway(self):
        from contextlib import nullcontext
        from app import storefront_payments
        self.insert_products()
        _, worker_id, _ = self.fixture.add_staff('web-cashier', [(1, 'sales')])
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=2,stock_status='in-stock' WHERE sku='VASE'")
        gateway=Mock(merchant_id='123',base='https://example.cardconnect.com/cardconnect/rest/')
        gateway.authorize.side_effect=lambda **kwargs:{'merchid':'123','retref':f'{gateway.authorize.call_count:012d}'}
        gateway.inquire.side_effect=lambda ref:{'merchid':'123','retref':ref,'respstat':'A',
            'orderid':gateway.authorize.call_args.kwargs['order_id'],
            'amount':f"{gateway.authorize.call_args.kwargs['cents']/100:.2f}",'setlstat':'Queued for Capture'}
        env={'POS_STOREFRONT_PUBLIC':'1','POS_CARDPOINTE_STOREFRONT_STAFF':str(worker_id),
             'POS_CARDPOINTE_STOREFRONT_REGISTER':'1'}
        with patch.dict(os.environ,env), patch.object(storefront_payments,'enabled',return_value=True), \
             patch.object(self.main,'production_payment_guard',return_value=None), \
             patch.object(self.main,'cardpointe_production_enabled',return_value=True), \
             patch.object(self.main,'cardpointe_storefront_enabled',return_value=True), \
             patch.object(self.main,'cardpointe_storefront_attempt_allowed',return_value=True), \
             patch.object(self.main,'production_gateway',return_value=gateway), \
             patch.object(self.main.cardpointe_settings,'lock',return_value=nullcontext()):
            self.api('PUT',body={'revision':0,'draft':{'shop':{'name':'Shop','phone':'8045550101','website_url':'https://shop.example.test'},
                'products':[{'sku':'VASE','fn_id':'public-internal-reference','availability':'available'}]}})
            self.api('POST','/publish',{'revision':1})
            self.api('POST','/activation',{'revision':2,'enabled':True})
            tomorrow=(datetime.now(ZoneInfo('America/New_York')).date()+timedelta(days=1)).isoformat()
            cart={'items':[{'product':'garden-vase','size':-1,'variant':'','quantity':2,'unit_cents':5525}],
                'name':'Website Buyer','email':'buyer@example.test','phone':'8045550182',
                'billing_address':'19 Garden Lane, Sample VA 23181','billing_street':'19 Garden Lane',
                'billing_city':'Sample','billing_state':'VA','billing_postal':'23181',
                'fulfillment':'pickup','date':tomorrow,'time':'12:00'}
            headers={'Origin':'https://pos.example.test'}
            quote=self.guest.post('/checkout/payment/quote',json=cart,headers=headers)
            self.assertEqual(quote.status_code,200,quote.text)
            q=quote.json(); payload={'request_key':q['request_key'],'secret':q['secret'],
                                   'token':'9000000000000000','expiry':'1230'}
            result=self.guest.post('/checkout/payment/submit',json=payload,headers=headers)
            self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(result.json()['status'],'awaiting_acceptance')
            accepted=self.admin.post('/api/web-orders/card/'+q['request_key'],json={'action':'accept'})
            self.assertEqual(accepted.status_code,200,accepted.text)
            result=self.guest.post('/checkout/payment/status',json={k:q[k] for k in ('request_key','secret')},headers=headers)
            self.assertEqual(result.json()['status'],'posted')
            self.assertEqual(self.guest.post('/checkout/payment/submit',json=payload,headers=headers).status_code,200)
            gateway.authorize.assert_called_once()
            self.assertEqual(gateway.authorize.call_args.kwargs['billing'],{
                'name':'Website Buyer','address':'19 Garden Lane','city':'Sample',
                'region':'VA','postal':'23181','country':'US'})
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='VASE'").fetchone()[0],0)
                self.assertEqual(db.execute('SELECT state FROM inventory_reservations WHERE request_key=?',('card:'+q['request_key'],)).fetchone()[0],'consumed')
                from app import storefront_visitors
                orders = storefront_visitors.history(db, cart["email"])
                self.assertEqual(len(orders), 1)
                self.assertEqual(orders[0]["reference"], result.json()["confirmation"]["order_number"])
                self.assertEqual(storefront_visitors.history(db, "other@example.test"), [])
                product_id=db.execute("SELECT rowid FROM catalog WHERE sku='VASE'").fetchone()[0]
            self.assertEqual(self.guest.get('/storefront.json').json()['products'][0]['availability'],'sold-out')
            updated=self.admin.put(f'/api/catalog/products/{product_id}',json={'sku':'VASE','name':'Garden vase','price':'55.25',
                'stock_quantity':-1,'stock_status':'in-stock','original_sku':'VASE','original_fn_id':'public-internal-reference'})
            self.assertEqual(updated.status_code,200,updated.text)
            self.assertEqual(self.guest.get('/storefront.json').json()['products'][0]['availability'],'available')
            second=self.guest.post('/checkout/payment/quote',json=cart,headers=headers)
            self.assertEqual(second.status_code,200,second.text)
            q2=second.json()
            result2=self.guest.post('/checkout/payment/submit',json={**payload,'request_key':q2['request_key'],'secret':q2['secret']},headers=headers)
            self.assertEqual(result2.status_code,200,result2.text)
            self.assertEqual(result2.json()['status'],'awaiting_acceptance')
            url='/api/web-orders/card/'+q2['request_key']
            original=gateway.inquire.side_effect
            gateway.inquire.side_effect=lambda ref:{**original(ref),'voidable':'Y',
                'setlstat':'Voided' if gateway.void.called else 'Queued for Capture'}
            rejected=self.admin.post(url,json={'action':'reject','reason':'Sold out'})
            self.assertEqual(rejected.status_code,200,rejected.text)
            self.assertEqual(rejected.json()['reversal'],'void')
            self.assertEqual(self.admin.post(url,json={'action':'accept'}).json()['status'],'rejected')
            gateway.void.assert_called_once()
            with closing(self.main.get_db()) as db:
                self.assertFalse(db.execute('SELECT 1 FROM checkout_requests WHERE request_key=?',(q2['request_key'],)).fetchone())
                self.assertEqual(db.execute('SELECT state FROM inventory_reservations WHERE request_key=?',('card:'+q2['request_key'],)).fetchone()[0],'released')
            self.assertEqual(gateway.authorize.call_count,2)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='VASE'").fetchone()[0],-1)

    def test_nested_and_multiple_collections_publish_and_reject_invalid_parents(self):
        self.insert_products()
        draft = {"shop": {"name": "Sample shop", "phone": "555-0100", "website_url": "https://example.test"},
                 "collections": [{"name": "Occasions"}, {"name": "Birthday", "parent": "Occasions"}],
                 "products": [{"sku": "VASE", "fn_id": "public-internal-reference", "availability": "available",
                               "collection": "Occasions", "additional_collections": "Birthday", "featured": True,
                               "featured_position": "2"}]}
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()
            self.assertEqual(saved["draft"]["products"][0]["featured_position"], "2")
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            self.assertIn("Garden vase", self.guest.get("/collections/birthday/").text)
            self.assertIn("Birthday", self.guest.get("/collections/occasions/").text)
            draft["collections"][0]["parent"] = "Birthday"
            self.api("PUT", body={"revision": 3, "draft": draft}, status=400)
            draft["collections"][0]["parent"] = "Missing"
            self.api("PUT", body={"revision": 3, "draft": draft}, status=400)

    def test_front_page_order_can_be_saved_and_published(self):
        self.insert_products()
        draft={'shop':{'name':'Sample shop','phone':'8045550101','website_url':'https://shop.example.test','featured_order':'random'},
               'products':[{'sku':'VASE','fn_id':'public-internal-reference','featured':True,'availability':'available'}]}
        result=self.api('PUT',body={'revision':0,'draft':draft}).json()
        self.assertEqual(result['draft']['shop']['featured_order'],'random')
        self.api('POST','/publish',{'revision':1})
        state=self.api('GET').json()
        self.assertEqual(state['draft']['shop']['featured_order'],'random')
        draft['shop']['featured_order']='invalid'
        self.api('PUT',body={'revision':2,'draft':draft},status=400)

    def test_duplicate_category_names_keep_parent_and_products_distinct(self):
        self.insert_products()
        draft={'shop':{'name':'Sample shop','phone':'8045550101','website_url':'https://shop.example.test'},
            'collections':[{'id':'source-1','name':'Flowers'}, {'id':'source-2','name':'Flowers'},
                           {'id':'source-3','name':'Roses','parent_id':'source-2'}],
            'products':[{'sku':'VASE','fn_id':'public-internal-reference','availability':'available','category_ids':['source-2','source-3']},
                        {'sku':'PRIVATE','fn_id':'secret-internal-reference','availability':'available','category_ids':['source-1']}]}
        with patch.dict(os.environ,{'POS_STOREFRONT_PUBLIC':'1'}):
            saved=self.api('PUT',body={'revision':0,'draft':draft}).json()['draft']
            self.assertEqual(saved['collections'][2]['parent_id'],'source-2')
            self.api('POST','/publish',{'revision':1})
            self.api('POST','/activation',{'revision':2,'enabled':True})
            first=self.guest.get('/collections/flowers/').text
            second=self.guest.get('/collections/flowers-2/').text
            self.assertIn('In-store only',first)
            self.assertNotIn('Garden vase',first)
            self.assertIn('Garden vase',second)
            self.assertNotIn('In-store only',second)
            self.assertIn('Roses',second)
            draft['collections'][0]['parent_id']='source-3'
            draft['collections'][1]['parent_id']='source-1'
            self.api('PUT',body={'revision':3,'draft':draft},status=400)

    def test_disabled_category_and_its_descendants_stay_out_of_public_website(self):
        self.insert_products()
        draft={'shop':{'name':'Sample shop','phone':'8045550101','website_url':'https://shop.example.test'},
            'collections':[{'id':'hidden','name':'Old flowers','enabled':False},
                           {'id':'child','name':'Old roses','parent_id':'hidden','enabled':True},
                           {'id':'live','name':'Fresh flowers','enabled':True}],
            'products':[{'sku':'VASE','fn_id':'public-internal-reference','availability':'available','category_ids':['child','live']},
                        {'sku':'PRIVATE','fn_id':'secret-internal-reference','availability':'available','collection':'Old flowers'}]}
        with patch.dict(os.environ,{'POS_STOREFRONT_PUBLIC':'1'}):
            saved=self.api('PUT',body={'revision':0,'draft':draft}).json()['draft']
            self.assertEqual(len(saved['collections']),3)
            self.assertIn('Old roses is enabled but hidden by its parent.', self.api('GET','/check').json()['warnings'])
            self.api('POST','/publish',{'revision':1})
            self.api('POST','/activation',{'revision':2,'enabled':True})
            public=self.guest.get('/storefront.json').json()
            self.assertEqual([c['name'] for c in public['collections']],['Fresh flowers'])
            self.assertEqual(self.guest.get('/collections/old-flowers/').status_code,404)
            self.assertEqual(self.guest.get('/collections/old-roses/').status_code,404)
            self.assertIn('Garden vase',self.guest.get('/collections/fresh-flowers/').text)

    def test_addons_require_listed_priced_products_and_render_on_product_page(self):
        self.insert_products()
        draft = {"shop": {"name": "Sample shop", "phone": "555-0100", "website_url": "https://example.test"},
                 "products": [{"sku": "VASE", "fn_id": "public-internal-reference", "availability": "available",
                               "addon_skus": "PRIVATE", "addon_label": "Make it special"},
                              {"sku": "PRIVATE", "fn_id": "secret-internal-reference", "availability": "available"}]}
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("PUT", body={"revision": 0, "draft": draft})
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            page = self.guest.get("/products/garden-vase/").text
            self.assertIn('data-storefront-addon', page)
            self.assertIn('Make it special', page)
            self.assertIn('data-cents="4200"', page)
            draft["products"][1]["listed"] = False
            self.api("PUT", body={"revision": 3, "draft": draft})
            self.api("POST", "/publish", {"revision": 4}, status=400)

    def test_reusable_addon_groups_are_published_and_validated(self):
        self.insert_products()
        draft = {"shop": {"name": "Sample shop", "phone": "555-0100", "website_url": "https://example.test"},
                 "addon_groups": [{"name": "Make it special", "addon_skus": "PRIVATE"}],
                 "products": [{"sku": "VASE", "fn_id": "public-internal-reference", "availability": "available",
                               "addon_group": "Make it special"},
                              {"sku": "PRIVATE", "fn_id": "secret-internal-reference", "availability": "available"}]}
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("PUT", body={"revision": 0, "draft": draft})
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            page = self.guest.get("/products/garden-vase/").text
            self.assertIn("Make it special", page)
            self.assertIn('data-storefront-addon', page)
            self.assertNotIn('addon_groups', self.guest.get('/storefront.json').json())
            draft["products"][0]["addon_group"] = "Missing"
            self.api("PUT", body={"revision": 3, "draft": draft}, status=400)
            draft["products"][0]["addon_group"] = "Make it special"
            draft["addon_groups"][0]["addon_skus"] = "VASE"
            self.api("PUT", body={"revision": 3, "draft": draft})
            self.api("POST", "/publish", {"revision": 4}, status=400)

    def test_catalog_edits_update_published_prices_without_publishing_draft(self):
        self.insert_products()
        draft = {"shop": {"name": "Sample shop", "phone": "555-0100", "website_url": "https://example.test"},
                 "products": [{"sku": "VASE", "fn_id": "public-internal-reference", "availability": "available"}]}
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("PUT", body={"revision": 0, "draft": draft})
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            draft["shop"]["name"] = "Unpublished draft name"
            self.api("PUT", body={"revision": 3, "draft": draft})
            with closing(self.main.get_db()) as db:
                product_id = db.execute("SELECT rowid FROM catalog WHERE sku='VASE'").fetchone()[0]
            result = self.admin.put(f"/api/catalog/products/{product_id}", json={"sku": "NEW-VASE", "name": "New vase", "price": "65.00", "category": "Signature", "original_sku": "VASE", "original_fn_id": "public-internal-reference"})
            self.assertEqual(result.status_code, 200, result.text)
            page = self.guest.get("/products/garden-vase/").text
            self.assertIn("$65.00", page)
            self.assertIn("New vase", page)
            self.assertNotIn("Unpublished draft name", page)
            state = self.api("GET").json()
            self.assertEqual(state["draft"]["products"][0]["sku"], "NEW-VASE")
            self.assertEqual(state["draft"]["shop"]["name"], "Unpublished draft name")
            from app import storefront_orders
            with self.assertRaises(storefront_orders.CheckoutConflict):
                storefront_orders.catalog_lines([("garden-vase", -1, "", 1, 5525)], self.guest.get("/storefront.json").json())
            product_data = {"sku": "NEW-VASE", "name": "New vase", "price": "65.00", "category": "Signature", "original_sku": "NEW-VASE", "original_fn_id": "public-internal-reference", "stock_status": "out-of-stock"}
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 200)
            self.assertEqual(self.guest.get("/storefront.json").json()["products"][0]["availability"], "sold-out")

            with self.assertRaises(storefront_orders.CheckoutConflict):
                storefront_orders.catalog_lines([("garden-vase", -1, "", 1, 6500)], self.guest.get("/storefront.json").json())
            product_data["stock_status"] = "in-stock"
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 200)
            self.assertEqual(self.guest.get("/storefront.json").json()["products"][0]["availability"], "available")
            product_data["stock_quantity"] = "2"
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 200)
            with closing(self.main.get_db()) as db:
                with self.assertRaises(storefront_orders.CheckoutConflict):
                    storefront_orders.validate_stock(db, [{"sku": "NEW-VASE", "quantity": 2}, {"sku": "NEW-VASE", "quantity": 1}])
            product_data["stock_quantity"] = "0"
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 200)
            self.assertEqual(self.guest.get("/storefront.json").json()["products"][0]["availability"], "sold-out")
            product_data["stock_quantity"] = "2"
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 200)
            self.assertEqual(self.guest.get("/storefront.json").json()["products"][0]["availability"], "available")
            product_data["stock_quantity"] = "-1"
            saved = self.admin.put(f"/api/catalog/products/{product_id}", json=product_data)
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()['product']['stock_quantity'], -1)
            with closing(self.main.get_db()) as db:
                storefront_orders.validate_stock(db, [{"sku": "NEW-VASE", "quantity": 1000}])
            product_data["stock_quantity"] = "-2"
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 400)
            product_data["stock_quantity"] = "2"
            product_data.pop("stock_status")
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 200)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT stock_status FROM catalog WHERE rowid=?", (product_id,)).fetchone()[0], "in-stock")
            product_data["stock_status"] = "invalid"
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 400)
            product_data["stock_status"] = "out-of-stock"
            self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=product_data).status_code, 200)
            deleted = self.admin.post("/api/catalog/delete", json={"products": [{"id": product_id, "sku": "NEW-VASE", "fn_id": "public-internal-reference"}]})
            self.assertEqual(deleted.status_code, 200, deleted.text)
            self.assertEqual(self.guest.get("/storefront.json").json()["products"][0]["availability"], "sold-out")
            with self.assertRaises(storefront_orders.CheckoutConflict):
                storefront_orders.catalog_lines([("garden-vase", -1, "", 1, 6500)], self.guest.get("/storefront.json").json())
            with closing(self.main.get_rw()) as db, db:
                db.execute("INSERT INTO catalog(sku,fn_id,name,price,stock_status) VALUES ('NEW-VASE','replacement','Replacement',65,'in-stock')")
                replacement = db.execute("SELECT rowid FROM catalog WHERE sku='NEW-VASE'").fetchone()[0]
            result = self.admin.put(f"/api/catalog/products/{replacement}", json={"sku": "NEW-VASE", "name": "Replacement", "price": "65.00", "original_sku": "NEW-VASE", "original_fn_id": "replacement", "stock_status": "in-stock"})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(self.guest.get("/storefront.json").json()["products"][0]["availability"], "sold-out")

    def test_catalog_preserves_active_stock_reservations(self):
        from app import inventory_reservations
        self.insert_products()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=3 WHERE sku='VASE'")
            product_id = db.execute("SELECT rowid FROM catalog WHERE sku='VASE'").fetchone()[0]
            inventory_reservations.reserve(db, "test-hold", {"VASE": 2})
        body = {"sku": "VASE", "name": "Garden vase", "price": "55.25", "stock_quantity": "1", "original_sku": "VASE", "original_fn_id": "public-internal-reference"}
        self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=body).status_code, 409)
        self.assertEqual(self.admin.post("/api/catalog/delete", json={"products": [{"id": product_id, "sku": "VASE", "fn_id": "public-internal-reference"}]}).status_code, 409)
        body.update(sku="NEW-VASE", stock_quantity="3")
        self.assertEqual(self.admin.put(f"/api/catalog/products/{product_id}", json=body).status_code, 200)
        with closing(self.main.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.assertEqual(db.execute("SELECT sku FROM inventory_reservation_lines WHERE request_key='test-hold'").fetchone()[0], "NEW-VASE")
            self.assertEqual(inventory_reservations.settle(db, "test-hold", "consume"), "consumed")
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='NEW-VASE'").fetchone()[0], 1)

    def test_admin_can_release_only_resolved_card_stock_holds(self):
        from app import inventory_reservations
        from contextlib import nullcontext
        self.insert_products()
        key='a'*32
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=1 WHERE sku='VASE'")
            inventory_reservations.reserve(db, 'card:'+key, {'VASE':1})
            db.execute("""INSERT INTO gateway_payment_attempts(id,checkout_key,provider,merchant,environment,amount_cents,actor,context_hash,status,created_at,updated_at)
                       VALUES('attempt',?,'cardpointe','123','production',1000,'1',?,'uncertain','now','now')""", (key, 'a'*64))
        path='/api/admin/storefront/stock-holds'
        self.assertEqual(self.guest.get(path).status_code,403)
        listed=self.admin.get(path).json()['rows'][0]
        self.assertFalse(listed['can_release'])
        with patch.object(self.main.cardpointe_settings, 'lock', return_value=nullcontext()):
            self.assertEqual(self.admin.post(path+'/'+key+'/release').status_code,409)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE gateway_payment_attempts SET status='declined' WHERE id='attempt'")
            self.assertTrue(self.admin.get(path).json()['rows'][0]['can_release'])
            self.assertEqual(self.admin.post(path+'/'+key+'/release').status_code,200)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ('card:'+key,)).fetchone()[0], 'released')
            self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='VASE'").fetchone()[0],1)

    def test_publish_snapshot_keeps_draft_and_internal_catalog_private(self):
        self.insert_products()
        sales, _, _ = self.fixture.add_staff("website-sales", [(1, "sales")])
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.assertEqual(self.guest.get("/").headers["location"], "/login")
            self.api("GET", client=self.guest, status=403)
            self.api("GET", client=sales, status=403)
            self.api("POST", "/publish", {"revision":0}, client=sales, status=403)
            self.api("POST", "/activation", {"revision":0,"enabled":True}, client=sales, status=403)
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
            self.assertEqual(self.guest.get("/assets/" + photo).status_code, 404)

            now = self.api("POST", "/publish", {"revision":1}).json()
            self.assertEqual(now["revision"], 2)
            self.assertFalse(now["live_enabled"])
            self.assertEqual(self.guest.get("/products/garden-vase/").status_code, 404)
            now = self.api("POST", "/activation", {"revision":2,"enabled":True}).json()
            page = self.guest.get("/products/garden-vase/")
            self.assertEqual(page.status_code, 200, page.text)
            self.assertEqual(self.guest.head("/products/garden-vase/").status_code, 200)
            self.assertIn('rel="canonical" href="https://shop.example.test/products/garden-vase/"', page.text)
            self.assertIn('<script type="application/ld+json">', page.text)
            self.assertNotIn("<script>alert(1)</script>", page.text)
            self.assertIn("../../assets/" + photo, page.text)
            self.assertIn("$55.25", page.text)
            live_image = self.guest.get("/assets/" + photo)
            self.assertEqual(live_image.headers["content-type"], "image/png")
            self.assertEqual(self.guest.get("/old-vase.html").headers["location"], "products/garden-vase/")
            self.assertEqual(self.guest.get("/products/garden-vase").headers["location"], "garden-vase/")
            sitemap = self.guest.get("/sitemap.xml").text
            self.assertIn("https://shop.example.test/delivery/west-point/", sitemap)
            self.assertIn("https://shop.example.test/pages/weddings/", sitemap)
            feed = self.guest.get("/storefront.json").json()
            self.assertEqual(feed["schema_version"], 1)
            self.assertEqual([row["sku"] for row in feed["products"]], ["VASE"])
            encoded = json.dumps(feed)
            for private in ("In-store only", "Staff products", "internal-reference", "13.75", '"cost"'):
                self.assertNotIn(private, encoded)

            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE catalog SET sku='NEW-VASE',name='New name',price=65 WHERE sku='VASE'")
            edited = now["draft"]
            edited["shop"]["headline"] = "A new draft"
            self.api("PUT", body={"revision":3,"draft":edited})
            self.assertNotIn("A new draft", self.guest.get("/").text)
            self.assertIn("A new draft", self.api("GET", "/preview/").text)
            self.assertEqual(self.guest.get("/storefront.json").json()["products"][0]["price_cents"], 5525)
            self.api("POST", "/publish", {"revision":4})
            current = self.guest.get("/storefront.json").json()["products"][0]
            self.assertEqual((current["price_cents"], current["sku"], current["slug"]), (6500, "NEW-VASE", "garden-vase"))
            unpublished = self.api("POST", "/unpublish", {"revision":5}).json()
            self.assertFalse(unpublished["enabled"])
            self.assertEqual(self.guest.get("/sitemap.xml").status_code, 404)
            self.assertEqual(self.guest.get("/").headers["location"], "/login")
            self.api("GET", "/download", status=404)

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
            self.assertEqual(self.guest.get("/").headers["location"], "/login")
            self.api("POST", "/activation", {"revision":3,"enabled":True}, status=400)
        self.api("GET", "/download", status=404)

    def test_explicit_activation_and_deactivation_preserve_the_saved_website(self):
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1", "POS_STOREFRONT_DESIGN": "atelier"}):
            model = self.api("GET").json()
            self.assertTrue(model["hosting_available"])
            self.assertFalse(model["enabled"])
            self.api("POST", "/activation", {"revision":0,"enabled":True}, status=400)
            self.api("PUT", body={"revision":0,"enabled":True,
                                  "draft":{"shop":{"name":"A Shop","phone":"8045550101","website_url":"https://shop.example.test"}}})
            guest = self.guest.get("/")
            self.assertEqual(guest.headers["location"], "/login")
            self.assertNotIn("data-storefront-design", self.admin.get("/").text)
            self.assertEqual(self.guest.get("/storefront.json").status_code, 404)
            self.assertEqual(self.guest.post("/checkout/", json={}).status_code, 404)
            published = self.api("POST", "/publish", {"revision":1,"enabled":True}).json()
            self.assertFalse(published["live_enabled"])
            self.assertEqual(self.guest.get("/").headers["location"], "/login")
            self.api("POST", "/activation", {"revision":1,"enabled":True}, status=409)
            self.api("POST", "/activation", {"revision":2,"enabled":"true"}, status=400)
            active = self.api("POST", "/activation", {"revision":2,"enabled":True}).json()
            self.assertTrue(active["enabled"])
            home = self.guest.get("/")
            self.assertIn('data-storefront-design="atelier"', home.text)
            self.assertIn("no-store", home.headers["Cache-Control"])
            self.assertEqual(self.guest.get("/checkout/").status_code, 200)
            off = self.api("POST", "/activation", {"revision":3,"enabled":False}).json()
            self.assertFalse(off["enabled"])
            self.assertTrue(off["has_published"])
            self.assertEqual(off["draft"], published["draft"])
            self.assertEqual(self.guest.get("/").headers["location"], "/login")
            self.assertEqual(self.guest.get("/storefront.json").status_code, 404)
            self.assertEqual(self.guest.post("/checkout/", json={}).status_code, 404)
            self.api("POST", "/activation", {"revision":4,"enabled":True})
            self.assertIn('data-storefront-design="atelier"', self.guest.get("/").text)
            self.api("POST", "/unpublish", {"revision":5})
            republished = self.api("POST", "/publish", {"revision":6}).json()
            self.assertFalse(republished["live_enabled"])
            self.assertEqual(self.guest.get("/").headers["location"], "/login")

    def test_website_default_pos_authentication_and_host_assigned_design(self):
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1", "POS_STOREFRONT_DESIGN": "atelier"}):
            draft = {"shop":{"name":"Public Flowers","phone":"8045550101","website_url":"https://flowers.example.test"},
                     "design":"garden"}
            self.api("PUT", body={"revision":0,"draft":draft})
            published = self.api("POST", "/publish", {"revision":1}).json()
            self.assertEqual(published["design"], "Atelier")
            self.assertNotIn("design", published["draft"])
            self.api("POST", "/activation", {"revision":2,"enabled":True})
            for client in (self.guest, self.admin):
                response = client.get("/?design=garden")
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn('data-storefront-design="atelier"', response.text)
                self.assertIn("Public Flowers", response.text)
            css = self.guest.get("/assets/site.css?design=garden").text
            self.assertIn("#6b4054", css)
            self.assertEqual(self.guest.get("/pos").headers["location"], "/login?next=/pos")
            self.assertEqual(self.guest.get("/api/orders").headers["location"], "/login?next=/api/orders")
            self.assertEqual(self.guest.get("/register").status_code, 303)
            self.assertEqual(self.guest.get("/static/index.html").headers["location"], "/pos")
            self.assertEqual(self.admin.get("/pos").status_code, 200)
            legacy = self.admin.get("/?register-ticket=1")
            self.assertNotIn('data-storefront-design', legacy.text)
            self.assertIn("script-src 'self'", self.admin.get("/pos").headers["Content-Security-Policy"])
            login = self.guest.get("/login?next=%2Fpos%3Fregister-ticket%3D1")
            self.assertIn('action="/login?next=%2Fpos%3Fregister-ticket%3D1"', login.text)
            form = {"username":"admin", "password":"owner password long"}
            login = self.guest.post("/login?next=%2Fpos%3Fregister-ticket%3D1", data=form)
            self.assertEqual(login.headers["location"], "/pos?register-ticket=1")
            self.assertEqual(self.admin.get("/login?next=%2F%2Fevil.example.test").headers["location"], "/pos")

    def seed_legacy_request(self, payload):
        from app import inventory_reservations, storefront_orders
        with closing(self.main.get_rw()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            published = json.loads(db.execute("SELECT published FROM storefront WHERE id=1").fetchone()[0])
            items = storefront_orders.catalog_lines(storefront_orders.requested_items(payload), published)
            details = dict(storefront_orders.contacts(payload), items=items, location_id=payload["location_id"],
                           subtotal_cents=sum(i["unit_cents"] * i["quantity"] for i in items))
            key = payload["request_key"]
            inventory_reservations.reserve(db, "web:" + key, {i["sku"]: i["quantity"] for i in items})
            db.execute("""INSERT INTO storefront_requests(request_key,digest,client_hash,created_at,details)
                       VALUES(?,'legacy','legacy',?,?)""", (key, self.main.now_iso(), json.dumps(details)))

    def test_checkout_requires_payment_and_legacy_request_can_still_be_reviewed(self):
        self.insert_products()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=2 WHERE sku='VASE'")
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1"}):
            self.api("PUT", body={"revision":0, "draft":{
                "shop":{"name":"Public Flowers","phone":"8045550101","website_url":"https://flowers.example.test"},
                "products":[{"sku":"VASE", "fn_id":"public-internal-reference", "availability":"available",
                             "sizes":[{"name":"Deluxe", "price":"65.00"}]}]}})
            self.api("POST", "/publish", {"revision":1})
            self.api("POST", "/activation", {"revision":2,"enabled":True})
            branch = {"id": self.fixture.branch, "code": "WEST", "name": "West Shop"}
            self.fixture.post(self.admin, "/api/admin/locations", {**branch, "active": False})
            self.assertNotIn(self.fixture.branch, [row["id"] for row in self.admin.get("/api/staff/session").json()["locations"]])
            self.fixture.post(self.admin, "/api/admin/locations", {**branch, "active": True, "storefront_selectable": False})
            self.fixture.post(self.admin, "/api/staff/location", {"location_id": self.fixture.branch})
            self.assertEqual(self.admin.get("/api/staff/session").json()["location"], self.fixture.branch)
            self.fixture.post(self.admin, "/api/staff/location", {"location_id": 1})
            self.fixture.post(self.admin, "/api/admin/locations", branch)
            choices = self.guest.get("/checkout/payment/context").json()["locations"]
            self.assertEqual([row["id"] for row in choices], [1])
            product = self.guest.get("/products/garden-vase/")
            self.assertIn("Add to cart", product.text)
            checkout = self.guest.get("/checkout/")
            self.assertEqual(checkout.headers["X-Robots-Tag"], "noindex, nofollow")
            self.assertNotIn("Send order request", checkout.text)
            self.assertNotIn("unpaid", checkout.text.lower())
            self.assertIn("disabled>Checkout</button>", checkout.text)
            self.assertIn('href="tel:8045550101"', checkout.text)
            for part in ("street", "unit", "city", "state", "postal"):
                self.assertIn(f'name="recipient_{part}"', checkout.text)
            self.assertNotIn("/checkout/", self.guest.get("/sitemap.xml").text)
            tomorrow = datetime.now(ZoneInfo("America/New_York")).date() + timedelta(days=1)
            item = {"product":"garden-vase", "size":0, "variant":"Deluxe", "quantity":2, "unit_cents":6500}
            payload = {"request_key":"a" * 32, "location_id":1, "items":[item], "name":"Sample Buyer", "email":"sample@flowers.test",
                       "phone":"8045550182", "billing_address":"19 Garden Lane, Sample VA 23181",
                       "fulfillment":"delivery","date":tomorrow.isoformat(), "recipient":"Sample Recipient",
                       "recipient_phone":"8045550183","address":"3 Flower Lane, Sample VA 23181",
                       "instructions":"Leave at reception", "message":"A note for you"}
            hidden = {**payload, "location_id": self.fixture.branch}
            result = self.guest.post("/checkout/estimate", json=hidden, headers={"Origin":"https://pos.example.test"})
            self.assertIn("Choose the store", result.text)
            from app import storefront_payments
            with patch.object(storefront_payments, "enabled", return_value=True):
                rejected_quote = self.guest.post("/checkout/payment/quote", json=hidden,
                                                 headers={"Origin":"https://pos.example.test"})
                self.assertIn("Choose the store", rejected_quote.text)
            for invalid in ({**item,"unit_cents":1}, {**item,"variant":"Another size"}, {**item,"product":"private"}):
                rejected = self.guest.post("/checkout/estimate", json={**payload,"items":[invalid]},
                                           headers={"Origin":"https://pos.example.test"})
                self.assertEqual(rejected.status_code, 400, rejected.text)
            blocked = self.guest.post("/checkout/", json=payload)
            self.assertEqual(blocked.status_code, 410)
            self.assertIn("require payment", blocked.text)
            self.assertEqual(self.api("GET", "/requests").json()["rows"], [])
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM inventory_reservations").fetchone()[0], 0)
            self.seed_legacy_request(payload)
            self.api("GET", "/requests", client=self.guest, status=403)
            rows = self.api("GET", "/requests").json()["rows"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["details"]["subtotal_cents"], 13000)
            self.assertNotIn(payload["email"], self.guest.get("/storefront.json").text)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 1)
            primary = next(row for row in self.admin.get("/api/admin/locations").json()["rows"] if row["id"] == 1)
            self.fixture.post(self.admin, "/api/admin/locations", {
                "id": 1, "name": primary["name"], "code": primary["code"], "storefront_selectable": False,
            })
            self.assertEqual(self.guest.get("/checkout/payment/context").json()["locations"], [])
            endpoint = "/requests/" + payload["request_key"]
            order = self.api("POST", endpoint, {"action":"draft"}).json()
            order_id = order["order_id"]
            self.assertEqual(self.api("POST", endpoint, {"action":"draft"}).json()["order_id"], order_id)
            with closing(self.main.get_db()) as db:
                saved = db.execute("SELECT is_draft,total_paid,delivery_date,card_message FROM orders WHERE entity_id=?", (order_id,)).fetchone()
                self.assertEqual(tuple(saved), (1, None, tomorrow.isoformat(), "A note for you"))
                self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (order_id,)).fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ("web:" + payload["request_key"],)).fetchone()[0], "reserved")
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE orders SET payment_method='cash' WHERE entity_id=?", (order_id,))
                db.execute("UPDATE order_items SET qty=3 WHERE entity_id=?", (order_id,))
            changed = self.admin.post(f"/api/order/{order_id}/draft", json={"is_draft":False})
            self.assertEqual(changed.status_code, 409, changed.text)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE order_items SET qty=2 WHERE entity_id=?", (order_id,))
            completed = self.admin.post(f"/api/order/{order_id}/draft", json={"is_draft":False})
            self.assertEqual(completed.status_code, 200, completed.text)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='VASE'").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT state FROM inventory_reservations WHERE request_key=?", ("web:" + payload["request_key"],)).fetchone()[0], "consumed")
            self.assertEqual(self.guest.get("/storefront.json").json()["products"][0]["availability"], "sold-out")
            self.assertEqual(self.admin.post(f"/api/order/{order_id}/draft", json={"is_draft":False}).status_code, 200)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='VASE'").fetchone()[0], 0)

    def test_unpaid_web_rejection_releases_stock_and_acceptance_creates_unpaid_ticket(self):
        self.insert_products()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=1 WHERE sku='VASE'")
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC":"1"}):
            self.api("PUT", body={"revision":0,"draft":{"shop":{"name":"Shop","phone":"8045550101","website_url":"https://shop.example.test"},
                "products":[{"sku":"VASE","fn_id":"public-internal-reference","availability":"available"}]}})
            self.api("POST", "/publish", {"revision":1})
            self.api("POST", "/activation", {"revision":2,"enabled":True})
            tomorrow=(datetime.now(ZoneInfo("America/New_York")).date()+timedelta(days=1)).isoformat()
            payload={"request_key":"c"*32,"location_id":1,"items":[{"product":"garden-vase","size":-1,"variant":"","quantity":1,"unit_cents":5525}],
                     "name":"Buyer","email":"buyer@example.test","phone":"8045550101","billing_address":"1 Main St, Town VA 23181",
                     "fulfillment":"pickup","date":tomorrow,"time":"10:00"}
            self.seed_legacy_request(payload)
            rejected=self.admin.post("/api/web-orders/request/"+payload["request_key"],
                                     json={"action":"reject","reason":"Unavailable"})
            self.assertEqual(rejected.status_code,200,rejected.text)
            self.seed_legacy_request({**payload, "request_key": "d" * 32})
            accepted=self.admin.post("/api/web-orders/request/"+"d"*32,json={"action":"accept"})
            self.assertEqual(accepted.status_code,200,accepted.text)
            with closing(self.main.get_db()) as db:
                eid=accepted.json()["order_id"]
                self.assertFalse(db.execute("SELECT is_draft FROM orders WHERE entity_id=?",(eid,)).fetchone()[0])
                self.assertFalse(db.execute("SELECT 1 FROM payments WHERE entity_id=?",(eid,)).fetchone())
                self.assertEqual(db.execute("SELECT stock_quantity FROM catalog WHERE sku='VASE'").fetchone()[0],0)

    def test_closing_website_request_releases_stock(self):
        self.insert_products()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE catalog SET stock_quantity=1 WHERE sku='VASE'")
        with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC":"1"}):
            self.api("PUT", body={"revision":0,"draft":{"shop":{"name":"Shop","phone":"8045550101","website_url":"https://shop.example.test"},
                "products":[{"sku":"VASE","fn_id":"public-internal-reference","availability":"available"}]}})
            self.api("POST", "/publish", {"revision":1})
            self.api("POST", "/activation", {"revision":2,"enabled":True})
            tomorrow=(datetime.now(ZoneInfo("America/New_York")).date()+timedelta(days=1)).isoformat()
            payload={"request_key":"c"*32,"location_id":1,"items":[{"product":"garden-vase","size":-1,"variant":"","quantity":1,"unit_cents":5525}],
                     "name":"Buyer","email":"buyer@example.test","phone":"8045550101","billing_address":"1 Main St, Town VA 23181",
                     "fulfillment":"pickup","date":tomorrow,"time":"10:00"}
            self.seed_legacy_request(payload)
            self.api("POST", "/requests/"+payload["request_key"], {"action":"close"})
            self.seed_legacy_request({**payload, "request_key": "d" * 32})
