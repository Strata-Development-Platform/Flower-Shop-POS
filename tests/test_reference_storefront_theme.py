"""Validate the shipped reference design against the storefront contract."""
from pathlib import Path
import unittest

from src.validate_storefront_theme import validate


class ReferenceThemeTest(unittest.TestCase):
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
