"""Validate the shipped reference design against the storefront contract."""
from pathlib import Path
import unittest
from unittest.mock import patch

from src.validate_storefront_theme import validate, sample
from app import storefront_pages


class ReferenceThemeTest(unittest.TestCase):
    def test_product_in_multiple_collections_for_builtin_and_reference_theme(self):
        data = sample()
        data["products"][0]["additional_collections"] = "Sympathy\nAnniversary"
        data["collections"].append({"name": "Sympathy", "slug": "sympathy", "description": ""})
        theme_root = Path(__file__).resolve().parents[1] / "themes"
        with patch.dict("os.environ", {"POS_STOREFRONT_THEME_DIR": str(theme_root)}):
            for design in ("garden", "reference-botanical"):
                with self.subTest(design=design):
                    html, _ = storefront_pages.render(data, "/collections/sympathy/", design=design)
                    self.assertIn("Seasonal roses", html)
                    self.assertIn(f'data-storefront-design="{design}"', html)

    def test_duplicate_names_do_not_mix_products_in_either_theme(self):
        data = sample()
        data['collections'] = [{'id':'one','name':'Flowers','slug':'flowers','description':'','parent_id':''},
                               {'id':'two','name':'Flowers','slug':'flowers-2','description':'','parent_id':''}]
        data['products'][0]['category_ids'] = ['two']
        theme_root = Path(__file__).resolve().parents[1] / 'themes'
        with patch.dict('os.environ', {'POS_STOREFRONT_THEME_DIR':str(theme_root)}):
            for design in ('garden','reference-botanical'):
                with self.subTest(design=design):
                    first,_ = storefront_pages.render(data,'/collections/flowers/',design=design)
                    second,_ = storefront_pages.render(data,'/collections/flowers-2/',design=design)
                    self.assertNotIn('Seasonal roses',first)
                    self.assertIn('Seasonal roses',second)

    def test_featured_products_order_and_legacy_fallback(self):
        rows = [{"featured": True, "featured_position": "12", "id": "a"},
                {"featured": True, "featured_position": "2", "id": "b"},
                {"featured": True, "id": "c"}]
        self.assertEqual([row["id"] for row in storefront_pages.featured_products(rows)], ["b", "a", "c"])
        self.assertEqual(storefront_pages.featured_products([{"featured": False}]), [{"featured": False}])
        same = [{"featured":True,"featured_position":"0","featured_sequence":"2","id":"later"},
                {"featured":True,"featured_position":"0","featured_sequence":"1","id":"first"}]
        self.assertEqual([row['id'] for row in storefront_pages.featured_products(same)], ['first','later'])

    def test_front_page_randomizes_only_selected_products(self):
        rows = [{"featured": True, "id": "a"}, {"featured": True, "id": "b"}, {"featured": False, "id": "c"}]
        with patch('random.sample', side_effect=lambda selected, count: list(reversed(selected))[:count]) as sample_rows:
            self.assertEqual([row['id'] for row in storefront_pages.featured_products(rows, 'random')], ['b','a'])
            sample_rows.assert_called_once()

    def test_nested_collection_links_show_under_parent(self):
        data = sample()
        data["collections"].append({"name": "Roses", "slug": "roses", "description": "", "parent": "Birthday"})
        theme_root = Path(__file__).resolve().parents[1] / "themes"
        with patch.dict("os.environ", {"POS_STOREFRONT_THEME_DIR": str(theme_root)}):
            for design in ("garden", "reference-botanical"):
                with self.subTest(design=design):
                    html, _ = storefront_pages.render(data, "/collections/birthday/", design=design)
                    self.assertIn('href="../roses/"', html)
                    self.assertIn('Roses', html)
                    self.assertIn(f'data-storefront-design="{design}"', html)

    def test_checkout_rejects_an_extra_script(self):
        root = Path(__file__).resolve().parents[1]
        render = storefront_pages.render
        def inject(data, path, **kwargs):
            html, mime = render(data, path, **kwargs)
            if path == "/checkout/" and not kwargs.get("preview"):
                html += '<script src="https://example.test/unknown.js"></script>'
            return html, mime
        with patch.object(storefront_pages, "render", side_effect=inject):
            with self.assertRaisesRegex(ValueError, "unexpected shared shopping scripts"):
                validate(root / "themes" / "reference-botanical")

    def test_reference_theme_all_routes(self):
        root = Path(__file__).resolve().parents[1]
        label, count = validate(root / "themes" / "reference-botanical")
        self.assertEqual(label, "Reference Botanical")
        self.assertGreaterEqual(count, 12)

    def test_extracted_builtin_designs(self):
        root = Path(__file__).resolve().parents[1] / "themes"
        for key, expected in (("garden", "Garden"), ("atelier", "Atelier")):
            with self.subTest(theme=key):
                label, count = validate(root / key)
                self.assertEqual(label, expected)
                self.assertGreaterEqual(count, 12)

    def test_premium_designs(self):
        root = Path(__file__).resolve().parents[1] / "themes"
        for key in ("timeless-elegance", "modern-botanical", "romantic-boutique", "country-garden"):
            with self.subTest(theme=key):
                label, count = validate(root / key)
                self.assertTrue(label)
                self.assertGreaterEqual(count, 12)

