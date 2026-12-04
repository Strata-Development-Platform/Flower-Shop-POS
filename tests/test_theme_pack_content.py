"""Shared branding and pages across the six storefront designs."""
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import os

from app import storefront_pages
from src.validate_storefront_theme import sample


class ThemePackContentTest(TestCase):
    def test_logo_custom_pages_and_old_publications(self):
        root = Path(__file__).resolve().parents[1] / "themes"
        designs = ("sunlit-florist", "blue-botanical", "country-garden", "modern-botanical", "romantic-boutique", "timeless-elegance")
        for design in designs:
            with self.subTest(design=design), patch.dict(os.environ, {"POS_STOREFRONT_THEME_DIR": str(root)}):
                data = sample()
                data["shop"]["logo"] = "a" * 32 + ".png"
                html, _ = storefront_pages.render(data, "/pages/weddings/", design=design)
                self.assertIn("a" * 32 + ".png", html)
                self.assertIn("Wedding flowers", html)
                self.assertIn('data-storefront-design="' + design + '"', html)
                data["shop"].pop("logo")
                html, _ = storefront_pages.render(data, "/", design=design)
                self.assertIn("Sample &amp; Stem", html)
                self.assertIn('data-storefront-design="' + design + '"', html)

