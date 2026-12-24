"""External storefront theme integration and fallback."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import os
import unittest

from app import storefront_themes
import test_storefront


class ExternalThemeTest(test_storefront.StorefrontTest):
    def test_external_theme_assignment_and_core_checkout(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "floral-custom"
            (root / "templates").mkdir(parents=True)
            (root / "assets").mkdir()
            manifest = {"id": "floral-custom", "name": "Custom floral", "version": "1.0",
                        "engine_version": "1",
                        "templates": {"home": "templates/home.html", "layout": "templates/layout.html",
                                      "products": "templates/product.html"},
                        "styles": ["assets/site.css"], "assets": ["assets/site.css"]}
            (root / "theme.json").write_text(json.dumps(manifest))
            (root / "templates/home.html").write_text('<h1>{{ shop.name }}</h1><p>Custom homepage</p>')
            (root / "templates/product.html").write_text('<h1>{{ item.title }}</h1>{{ product_action }}')
            (root / "templates/layout.html").write_text('<header>{{ navigation_html }}</header><main id="content">{{ content }}</main>')
            (root / "assets/site.css").write_text('body{background:#f5efe7}')
            self.insert_products()
            with patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1", "POS_STOREFRONT_DESIGN": "floral-custom",
                                         "POS_STOREFRONT_THEME_DIR": directory}):
                self.api("PUT", body={"revision": 0, "draft": {
                    "shop": {"name": "A & B Flowers", "phone": "8045550101", "website_url": "https://flowers.example.test"},
                    "products": [{"sku": "VASE", "fn_id": "public-internal-reference", "availability": "available"}]}})
                self.assertEqual(self.api("GET").json()["design"], "Custom floral")
                self.assertIn("Custom homepage", self.api("GET", "/preview/").text)
                self.api("POST", "/publish", {"revision": 1})
                self.api("POST", "/activation", {"revision": 2, "enabled": True})
                home = self.guest.get("/")
                self.assertIn("Custom homepage", home.text)
                self.assertIn("A &amp; B Flowers", home.text)
                self.assertIn('data-storefront-design="floral-custom"', home.text)
                self.assertIn("rel=\"canonical\"", home.text)
                self.assertIn("#f5efe7", self.guest.get("/assets/theme.css").text)
                self.assertEqual(self.guest.get("/assets/theme/site.css").status_code, 200)
                self.assertEqual(self.guest.get("/assets/theme/theme.json").status_code, 404)
                product = self.guest.get("/products/garden-vase/").text
                self.assertEqual(product.count("data-storefront-add"), 1)
                self.assertIn("data-storefront-checkout", self.guest.get("/checkout/").text)
                (root / "templates/layout.html").write_text("<p>Broken layout</p>")
                self.assertIn('data-storefront-design="garden"', self.guest.get("/").text)

    def test_external_theme_rejects_traversal_and_bad_versions(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"POS_STOREFRONT_THEME_DIR": directory}):
            with self.assertRaises(ValueError):
                storefront_themes.load("../private")
            root = Path(directory) / "custom"
            root.mkdir()
            manifest = {"id": "custom", "name": "Custom", "version": "1", "engine_version": "2"}
            (root / "theme.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                storefront_themes.load("custom")
            manifest.update(engine_version="1", templates={"home": "../private.html"})
            (root / "theme.json").write_text(json.dumps(manifest))
            with self.assertRaises(ValueError):
                storefront_themes.load("custom")

    def test_restricted_design_checks_host_before_selection_preview_and_assets(self):
        from app import storefront_operator
        from src import storefront_design_manager

        key = "private-design"
        origin = "https://shop.example.test"
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            "POS_STOREFRONT_THEME_DIR": directory, "POS_STOREFRONT_PUBLIC": "1",
            "POS_STOREFRONT_ORIGIN": "https://SHOP.example.test:443/",
        }):
            root = Path(directory) / key
            (root / "templates").mkdir(parents=True)
            (root / "assets").mkdir()
            manifest = {"id": key, "name": "Private design", "version": "1",
                        "engine_version": "1-restricted", "allowed_origins": [origin],
                        "templates": {"home": "templates/home.html"},
                        "styles": ["assets/site.css"], "assets": ["assets/photo.webp"]}
            (root / "theme.json").write_text(json.dumps(manifest))
            (root / "templates/home.html").write_text("<h1>Private heading</h1>")
            (root / "assets/site.css").write_text("body{color:teal}")
            (root / "assets/photo.webp").write_bytes(b"private image")
            self.assertEqual(storefront_design_manager.inventory(directory)[0][0], key)
            self.assertIn(key, dict(storefront_operator.available_themes()))
            storefront_operator.manage(self.main, "save", "1", key)
            self.insert_products()
            self.api("PUT", body={"revision": 0, "draft": {
                "shop": {"name": "Shop", "phone": "123", "website_url": origin},
                "products": [{"sku": "VASE", "fn_id": "public-internal-reference"}]}})
            self.assertIn("Private heading", self.api("GET", "/preview/").text)
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            self.assertIn("Private heading", self.guest.get("/").text)
            self.assertIn("teal", self.guest.get("/assets/theme.css").text)
            self.assertEqual(self.guest.get("/assets/theme/photo.webp").content, b"private image")

            # A migrated database, matching website URL, alias or Host must not grant access.
            for denied in ("", "https://shop.example.test.other.test", "https://other.test"):
                with self.subTest(origin=denied), patch.dict(os.environ, {
                    "POS_STOREFRONT_ORIGIN": denied, "POS_STOREFRONT_ALIASES": "shop.example.test",
                }):
                    self.assertEqual(storefront_design_manager.inventory(directory), [])
                    self.assertNotIn(key, dict(storefront_operator.available_themes()))
                    with self.assertRaises(storefront_themes.ThemeUnavailable):
                        storefront_design_manager.assignment(directory, key)
                    with self.assertRaises(ValueError):
                        storefront_operator.manage(self.main, "save", "1", key)
                    self.assertNotIn("Private design", self.api("GET").json()["design"])
                    for page in (self.api("GET", "/preview/"), self.guest.get("/")):
                        self.assertIn('data-storefront-design="garden"', page.text)
                        self.assertNotIn("Private heading", page.text)
                    for path in ("/assets/theme.css", "/assets/theme/photo.webp"):
                        self.api("GET", "/preview" + path, status=404)
                        self.assertEqual(self.guest.get(path, headers={"host": "shop.example.test"}).status_code, 404)

    def test_restricted_manifest_fails_closed(self):
        origin = "https://shop.example.test"
        manifest = {"id": "custom", "name": "Custom", "version": "1", "engine_version": "1-restricted"}
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"POS_STOREFRONT_ORIGIN": origin}):
            def load(**fields):
                return storefront_themes.Theme(Path(directory), "custom", manifest={**manifest, **fields})

            with self.assertRaises(ValueError):
                load()
            with self.assertRaises(ValueError):
                load(engine_version="1", allowed_origins=[origin])
            for invalid in ([], origin, None, [42], [origin, None], ["https://*.test"],
                            ["http://shop.example.test"], [origin + ":8443"], [origin + "/path"],
                            ["https://user@shop.example.test"], [origin + "?ignored"]):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    load(allowed_origins=invalid)
            self.assertEqual(load(allowed_origins=["https://other.test", origin]).label, "Custom")
            del os.environ["POS_STOREFRONT_ORIGIN"]
            with self.assertRaises(storefront_themes.ThemeUnavailable):
                load(allowed_origins=[origin])
            self.assertEqual(load(engine_version="1").label, "Custom")
