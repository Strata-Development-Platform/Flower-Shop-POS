import os
from pathlib import Path
import unittest
from unittest.mock import patch

from app import storefront_operator, storefront_pages
from src.validate_storefront_theme import sample, validate


class VirginiaHeritageTest(unittest.TestCase):
    design = "virginia-heritage"

    def test_bundled_assignment_and_routes(self):
        root = Path(__file__).resolve().parents[1]
        with patch.dict(os.environ, {"POS_STOREFRONT_THEME_DIR": ""}):
            self.assertIn((self.design, "Virginia Heritage"), storefront_operator.available_themes())
            self.assertEqual(storefront_pages.design_label(self.design), "Virginia Heritage")
        self.assertEqual(validate(root / "themes" / self.design)[0], "Virginia Heritage")
        manifest = (root / "src/clean_release_files.txt").read_text().splitlines()
        for file in (root / "themes" / self.design).rglob("*"):
            if file.is_file():
                self.assertIn(file.relative_to(root).as_posix(), manifest)

    def test_nested_cover_and_featured_fallback_without_changing_publication(self):
        data = sample()
        data["collections"] = [
            dict(id="parent", name="Occasions", slug="occasions", description=""),
            dict(id="child", parent_id="parent", name="Roses", slug="roses", description=""),
            dict(id="other", name="Roses", slug="other", description=""),
        ]
        photo = "a" * 32 + ".jpg"
        data["products"][0].update(photo=photo, category_ids=["child"], availability="sold-out")
        with patch.dict(os.environ, {"POS_STOREFRONT_THEME_DIR": ""}):
            html, _ = storefront_pages.render(data, "/", design=self.design, preview=True)
        self.assertIn('data-storefront-design="virginia-heritage"', html)
        self.assertEqual(html.count('src="assets/' + photo + '"'), 3)
        self.assertIn("Sold out", html)
        self.assertIn('href="collections/roses/"', html)
        tiles = html.split('<section class="collections"', 1)[1].split('</section>', 1)[0]
        self.assertNotIn('href="collections/roses/"', tiles)
        self.assertIn('href="collections/other/"', html)
        self.assertNotIn('href="checkout/"', html)
        self.assertNotIn("cover_photo_url", data["collections"][0])

    def test_direct_cover_precedes_descendant_and_missing_images_are_optional(self):
        rows = [dict(category_key="a", parent_key=""), dict(category_key="b", parent_key="a"),
                dict(category_key="c", parent_key="")]
        storefront_pages.collection_covers(rows, [
            dict(category_keys=["b"], photo_url="child"),
            dict(category_keys=["a"], photo_url=""),
            dict(category_keys=["a"], photo_url="parent"),
        ])
        self.assertEqual([r["cover_photo_url"] for r in rows], ["parent", "child", ""])
        data = sample()
        data.update(products=[], collections=[], locations=[])
        with patch.dict(os.environ, {"POS_STOREFRONT_THEME_DIR": ""}):
            html, _ = storefront_pages.render(data, "/", design=self.design)
        self.assertIn('class="welcome plain"', html)
        self.assertIn('href="checkout/"', html)
        self.assertNotIn("<img", html)

    def test_assigned_cover_and_distinct_product_photos(self):
        rows = [dict(category_key=k, parent_key="") for k in "abc"]
        rows[0]["photo_url"] = "assigned"
        products = [dict(category_keys=list("abc"), photo_url=p)
                    for p in ("hero", "assigned", "first", "second")]
        storefront_pages.collection_covers(rows, products, "hero")
        self.assertEqual([r["cover_photo_url"] for r in rows], ["assigned", "first", "second"])

    def test_bloom_information_pages_keep_editor_content_and_actions(self):
        data = sample()
        data["shop"].update(heritage_layout="bloom", consultations=True, contact_form=True,
                            email="shop@example.test", about_html="<p><em>Our story</em></p>")
        data["pages"][0].update(
            photo="a"*32 + ".jpg", link_url="https://example.test/gallery", link_label="Portfolio",
            consultation_link=True, gallery=[dict(photo="b"*32 + ".jpg", caption="Roses & lilies")])

        def render(path, preview=False):
            return storefront_pages.render(data, path, design=self.design, preview=preview)[0]

        for preview in (False, True):
            about = render("/about/", preview)
            self.assertIn('<div class="shop-prose"><p><em>Our story</em></p>', about)
            self.assertIn('aria-label="Visit our shops"', about)
            gallery = render("/pages/weddings/", preview)
            self.assertIn('class="page-actions"', gallery)
            self.assertIn('href="../../request-a-consultation/"', gallery)
            self.assertIn('href="https://example.test/gallery"', gallery)
            self.assertIn('<figcaption>Roses &amp; lilies</figcaption>', gallery)
            self.assertNotIn("bp-reading", gallery)
            for path, form in (("/contact/", "contact"), ("/request-a-consultation/", "consultation")):
                html = render(path, preview)
                self.assertEqual(html.count(f'data-visitor="{form}"'), 1)
                self.assertEqual("<fieldset disabled>" in html, preview)
        policy = render("/policies/delivery/")
        self.assertIn('href="../../delivery/">View delivery areas', policy)
        self.assertIn('href="mailto:shop@example.test"', policy)
        self.assertIn('id="store-map"', render("/locations/main/"))
        data["locations"][0]["map_mode"] = "off"
        self.assertNotIn("<iframe", render("/locations/main/"))
        for path in ("/", "/catalog/", "/products/roses/", "/checkout/"):
            self.assertNotIn('class="bloom-page', render(path))

    def test_bloom_delivery_links_are_grouped_without_reordering_saved_areas(self):
        data = sample()
        data["shop"]["heritage_layout"] = "bloom"
        data["areas"].extend([dict(data["areas"][0], name="ashland", slug="ashland"),
                              dict(data["areas"][0], name="23181", slug="23181", kind="zip")])
        html = storefront_pages.render(data, "/delivery/", design=self.design)[0]
        for kind in ("town", "zip"):
            self.assertIn(f'href="#delivery-{kind}"', html)
            self.assertIn(f'id="delivery-{kind}"', html)
        self.assertNotIn("#delivery-facility", html)
        self.assertLess(html.index('href="ashland/"'), html.index('href="sample/"'))
        self.assertEqual(data["areas"][0]["name"], "Sample")
        data["shop"]["heritage_layout"] = ""
        classic = storefront_pages.render(data, "/delivery/", design=self.design)[0]
        self.assertNotIn("#delivery-town", classic)
        self.assertLess(classic.index('href="sample/"'), classic.index('href="ashland/"'))

    def test_bloom_editor_round_trip_navigation_and_preview(self):
        from app import storefront
        settings = storefront.normalize(None, {"shop": {
            "heritage_layout": "bloom", "bloom_heading": "Roses & <lilies>",
            "bloom_link_1": "group:parent", "bloom_label_1": "Occasions",
            "bloom_target": "page:weddings", "bloom_section_1": "visit",
            "bloom_section_5": "off", "bloom_button": "Plan a wedding",
        }})["shop"]
        data = sample()
        data["shop"].update({k: v for k, v in settings.items() if k.startswith(("bloom_", "heritage_"))})
        data["collections"] = [dict(id="parent", name="Flowers", slug="flowers", description=""),
                               dict(id="child", parent_id="parent", name="Roses", slug="roses", description="")]
        def render(path, preview=False):
            return storefront_pages.render(data, path, design=self.design, preview=preview)[0]
        html = render("/")
        self.assertIn("Roses &amp; &lt;lilies&gt;", html)
        self.assertIn('href="pages/weddings/">Plan a wedding', html)
        self.assertIn('href="collections/roses/"', html)
        self.assertIn('href="checkout/"', html)
        self.assertIn('src="assets/theme/bloom.webp"', html)
        self.assertLess(html.index('class="visit"'), html.index('class="collections"'))
        self.assertEqual(render("/checkout/").count("data-storefront-checkout"), 1)
        preview = render("/catalog/", True)
        self.assertIn('role="search"', preview)
        self.assertNotIn('href="../checkout/"', preview)
        self.assertNotIn("cart.js", preview)
        data["shop"].update(bloom_target="javascript:alert(1)", bloom_image="shop", photo="b"*32+".jpg")
        html = render("/")
        self.assertNotIn("javascript:", html)
        self.assertIn('href="catalog/">Plan a wedding', html)
        self.assertIn('src="assets/' + "b"*32 + '.jpg"', html)
        asset, mime = storefront_pages.render(data, "/assets/theme/bloom.webp", design=self.design)
        self.assertEqual((asset[8:12], mime), (b"WEBP", "image/webp"))
