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
