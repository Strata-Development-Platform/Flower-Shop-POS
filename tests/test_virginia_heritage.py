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
