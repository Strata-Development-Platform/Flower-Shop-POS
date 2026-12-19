"""Validate a host-installed storefront theme against representative public pages."""
import argparse
from html.parser import HTMLParser
import os
from pathlib import Path
from unittest.mock import patch

from app import storefront_pages, storefront_themes


class PageCheck(HTMLParser):
    def __init__(self):
        super().__init__()
        self.main = self.add = self.checkout = self.h1 = 0
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "main" and attrs.get("id") == "content":
            self.main += 1
        if tag == "h1":
            self.h1 += 1
        if tag == "form":
            self.add += "data-storefront-add" in attrs
            self.checkout += "data-storefront-checkout" in attrs
        if tag == "script" and attrs.get("src"):
            self.scripts.append(attrs["src"])


def sample():
    shop = dict.fromkeys(("name", "headline", "intro", "announcement", "phone", "email", "about", "delivery",
                          "substitutions", "returns", "privacy", "seo_title", "seo_description", "photo", "photo_alt",
                          "website_url", "order_url", "instagram", "facebook", "pinterest"), "")
    shop.update(name="Sample & Stem", headline="Fresh seasonal flowers", intro="Local florist.",
                phone="8045550101", website_url="https://example.test", about="Our story",
                delivery="Local delivery", returns="Call the shop", privacy="Privacy policy")
    product = dict(slug="roses", title="Seasonal roses", subtitle="Hand arranged", description="Fresh roses",
                   collection="Birthday", price_cents=6500, availability="available", featured=True,
                   photo="", photo_alt="", sku="ROSES", sizes=[], order_url="", seo_title="", seo_description="")
    return {"shop": shop, "products": [product],
            "collections": [{"name":"Birthday", "slug":"birthday", "description":"Birthday flowers"}],
            "locations": [{"name":"Main shop", "slug":"main", "city":"Sample", "region":"VA", "zip":"23181",
                           "address":"14 Flower Lane", "phone":"8045550101", "hours":"Monday–Friday",
                           "special_hours":"", "description":"Visit us", "directions_url":""}],
            "areas": [{"name":"Sample", "slug":"sample", "region":"VA", "zips":"23181", "description":"Local delivery"}],
            "pages": [{"title":"Weddings", "slug":"weddings", "description":"Wedding flowers", "photo":"",
                       "photo_alt":"", "link_url":"", "link_label":""}], "redirects":[]}


def validate(directory):
    directory = Path(directory).absolute()
    key = directory.name
    with patch.dict(os.environ, {"POS_STOREFRONT_THEME_DIR": str(directory.parent)}):
        theme = storefront_themes.load(key)
        data = sample()
        paths = storefront_pages.routes(data)
        for path, (section, _) in paths.items():
            for preview in (False, True):
                if preview and section == "checkout":
                    continue
                html, mime = storefront_pages.render(data, path, preview=preview, design=key)
                if mime != "text/html" or f'data-storefront-design="{key}"' not in html:
                    raise ValueError(f"{path}: theme fell back to the default design.")
                parser = PageCheck()
                parser.feed(html)
                if parser.main != 1 or parser.h1 != 1:
                    raise ValueError(f"{path}: expected exactly one main content region and H1.")
                if parser.add != int(section == "products" and not preview):
                    raise ValueError(f"{path}: shared product purchase form missing or duplicated.")
                if parser.checkout != int(section == "checkout"):
                    raise ValueError(f"{path}: shared checkout missing or duplicated.")
                if preview and parser.scripts:
                    raise ValueError(f"{path}: preview must not load a shopping script.")
                assets = [] if preview else (["/assets/cardpointe-tokenizer.js", "/assets/storefront-payment.js"]
                                               if section == "checkout" else []) + ["/assets/cart.js"]
                expected_scripts = [storefront_pages.cart_url(path) if asset == "/assets/cart.js"
                                    else storefront_pages.relative(path, asset) for asset in assets]
                if parser.scripts != expected_scripts:
                    raise ValueError(f"{path}: unexpected shared shopping scripts.")
        return theme.label, len(paths)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Theme directory containing theme.json")
    args = parser.parse_args()
    try:
        label, count = validate(args.directory)
    except ValueError as exc:
        parser.exit(1, f"Theme validation failed: {exc}\n")
    print(f"{label}: {count} public routes and applicable previews validated.")
