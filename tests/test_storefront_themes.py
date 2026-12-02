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
