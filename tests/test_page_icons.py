"""Page icons must work for visitors, staff and installed POS apps."""
from contextlib import closing
from html.parser import HTMLParser
from io import BytesIO
import os
import unittest
from unittest.mock import patch
from urllib.parse import urljoin

from PIL import Image

import test_storefront


class IconLinks(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.urls = {}
        self.feed(page.text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and attrs.get("rel") in ("icon", "apple-touch-icon"):
            self.urls[attrs["rel"]] = attrs["href"]


class PageIconTest(unittest.TestCase):
    def setUp(self):
        self.shop = test_storefront.StorefrontTest("runTest")
        self.addCleanup(self.shop.doCleanups)
        self.shop.setUp()
        self.guest, self.admin = self.shop.guest, self.shop.admin

    def check_icons(self, client, path, prefix):
        page = client.get(path)
        self.assertEqual(page.status_code, 200, path)
        links = IconLinks(page).urls
        for rel, size in (("icon", 64), ("apple-touch-icon", 192)):
            name = f"flower-shop-pos-{size}.png"
            url = urljoin(path, links[rel])
            self.assertEqual(url, prefix + name, path)
            icon = client.get(url)
            self.assertEqual(icon.status_code, 200, url)
            self.assertEqual(icon.headers["content-type"], "image/png")
            self.assertEqual(icon.content, (self.shop.main.APP / "static" / name).read_bytes())
            with Image.open(BytesIO(icon.content)) as image:
                self.assertEqual(image.size, (size, size))

    def test_pos_pages_and_install_icons(self):
        self.check_icons(self.guest, "/login", "/static/")
        for path in ("/", "/pos", "/register"):
            self.check_icons(self.admin, path, "/static/")
        self.assertEqual(self.guest.get("/favicon.ico").content,
                         self.guest.get("/static/flower-shop-pos-64.png").content)
        icons = self.guest.get("/static/pos.webmanifest").json()["icons"]
        self.assertEqual({icon["sizes"] for icon in icons}, {"192x192", "512x512"})
        for icon in icons:
            size = int(icon["sizes"].split("x")[0])
            self.assertEqual(icon["src"], f"/static/flower-shop-pos-{size}.png")
            with Image.open(BytesIO(self.guest.get(icon["src"]).content)) as image:
                self.assertEqual(image.size, (size, size))

    @patch.dict(os.environ, {"POS_STOREFRONT_PUBLIC": "1", "POS_STOREFRONT_DESIGN": "virginia-heritage"})
    def test_preview_and_public_icons_when_pos_is_lan_only(self):
        draft = {"shop": {"name": "Sample", "phone": "8045550101", "website_url": "https://shop.example.test"},
                 "pages": [{"title": "Weddings"}]}
        self.shop.api("PUT", body={"revision": 0, "draft": draft})
        preview = self.shop.base + "/preview/"
        self.check_icons(self.admin, preview + "pages/weddings/", preview + "assets/")
        self.assertEqual(self.guest.get("/assets/flower-shop-pos-64.png").status_code, 404)
        self.shop.api("POST", "/publish", {"revision": 1})
        self.shop.api("POST", "/activation", {"revision": 2, "enabled": True})
        with closing(self.shop.main.get_rw()) as db, db:
            db.execute("UPDATE settings SET value='lan_http' WHERE key='access_mode'")
        self.assertEqual(self.guest.get("/static/flower-shop-pos-64.png").status_code, 403)
        for path in ("/", "/pages/weddings/", "/checkout/"):
            self.check_icons(self.guest, path, "/assets/")
        with patch.dict(os.environ, {"POS_STOREFRONT_DESIGN": "garden"}):
            self.check_icons(self.guest, "/catalog/", "/assets/")
        self.assertEqual(self.guest.get("/assets/pos.webmanifest").status_code, 404)
