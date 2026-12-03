"""Validate the shipped reference design against the storefront contract."""
from pathlib import Path
import unittest
from unittest.mock import patch

from src.validate_storefront_theme import validate
from app import storefront_pages


class ReferenceThemeTest(unittest.TestCase):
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
