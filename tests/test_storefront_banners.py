"""Season and holiday selection, staff previews and public photo isolation."""
from contextlib import closing
from datetime import date, datetime
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from PIL import Image

from app import storefront, storefront_banners as banners
import test_storefront


def calendar():
    slots = {key: {"label": key.title(), "image": "assets/flowers.jpg", "alt": "A bouquet"}
             for key in banners.SEASONS}
    for key, day, lead, extra in [
        ("new-year", "01-01", 6, 2), ("winter-sale", "12-25", 24, 0),
        ("moving", {"2027": "03-28", "2028": "04-16"}, 10, 0),
        ("spring-sale", "03-26", 4, 0),
    ]:
        slots[key] = {**slots["spring"], "label": key.title(), "on": day, "before": lead, "after": extra}
    return slots


class CalendarTest(unittest.TestCase):
    def test_boundaries_overlaps_and_annual_recovery(self):
        slots = banners.check_calendar(calendar(), ["assets/flowers.jpg"])
        for day, expected in [
            ("2026-11-30", "autumn"), ("2026-12-01", "winter-sale"), ("2026-12-25", "winter-sale"),
            ("2026-12-26", "new-year"), ("2027-01-03", "new-year"), ("2027-01-04", "winter"),
            ("2027-03-01", "spring"), ("2027-03-18", "moving"), ("2027-03-26", "spring-sale"),
            ("2027-03-27", "moving"), ("2027-03-29", "spring"), ("2027-06-01", "summer"),
            ("2027-09-01", "autumn"), ("2028-02-29", "winter"), ("2028-04-16", "moving"),
            ("2029-04-16", "spring"),
        ]:
            with self.subTest(day=day):
                self.assertEqual(banners.active(slots, {}, date.fromisoformat(day)), expected)
        self.assertEqual(banners.active(slots, {"spring-sale": {"skip": True}}, date(2027, 3, 26)), "moving")

    def test_invalid_calendar_and_draft(self):
        for changes in [{"on": "02-29"}, {"on": {"2026": "02-31"}}, {"before": 61},
                        {"after": -1}, {"before": True}, {"on": []}, {"image": "../assets/private.jpg"}]:
            slots = calendar()
            slots["moving"].update(changes)
            with self.assertRaises(ValueError):
                banners.check_calendar(slots, ["assets/flowers.jpg"])
        with self.assertRaises(ValueError):
            banners.check_calendar({"winter": calendar()["winter"]}, ["assets/flowers.jpg"])
        for invalid in [[], {"__proto__": {}}, {"constructor": {}}, {"winter": {"skip": True}},
                        {"spring": {"focus": "bad"}}, {"new-year": {"skip": "yes"}},
                        {"summer": {"photo": "../file.jpg"}}]:
            with self.assertRaises(ValueError):
                storefront.banner_overrides({"banners": invalid})


class BannerWorkflowTest(unittest.TestCase):
    setUp = test_storefront.StorefrontTest.setUp
    api = test_storefront.StorefrontTest.api

    def test_staff_changes_override_only_one_banner_after_publication(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {
                "POS_STOREFRONT_PUBLIC": "1", "POS_STOREFRONT_THEME_DIR": directory,
                "POS_STOREFRONT_DESIGN": "seasonal-test", "POS_STOREFRONT_ORIGIN": "https://example.test"}):
            root = Path(directory) / "seasonal-test"
            (root / "assets").mkdir(parents=True)
            (root / "templates").mkdir()
            (root / "assets/flowers.jpg").write_bytes(b"default")
            (root / "templates/home.html").write_text(
                '<h1>{{ banner.key }}</h1><img src="{{ banner.photo_url }}" '
                'alt="{{ banner.photo_alt }}" class="{{ banner.focus }}">')
            (root / "theme.json").write_text(json.dumps({
                "name": "Seasonal", "id": root.name, "version": "1", "engine_version": "1-restricted",
                "allowed_origins": ["https://example.test"], "assets": ["assets/flowers.jpg"],
                "templates": {"home": "templates/home.html"}, "seasonal_banners": calendar()}))
            # Use a local time close to midnight when UTC is already on the next day.
            now = datetime(2026, 12, 25, 23, 59, tzinfo=ZoneInfo("America/New_York"))
            clock = self.enterContext(patch.object(storefront.storefront_schedule, "clock", return_value=now))
            draft = {"shop": {"name": "Shop", "phone": "555", "website_url": "https://example.test"}}
            saved = self.api("PUT", body={"revision": 0, "draft": draft}).json()
            self.assertEqual(saved["banners"]["active"], "winter-sale")
            self.assertEqual(saved["banners"]["zone"], "America/New_York")
            self.api("POST", "/publish", {"revision": 1})
            self.api("POST", "/activation", {"revision": 2, "enabled": True})
            picture = BytesIO()
            Image.new("RGB", (32, 24), "blue").save(picture, format="PNG")
            name = self.admin.post(self.base + "/photos", content=picture.getvalue()).json()["photo"]
            draft["shop"]["banners"] = {"new-year": {"photo": name, "photo_alt": "Pine & <roses>", "focus": "top"}}
            saved = self.api("PUT", body={"revision": 3, "draft": draft}).json()
            self.assertEqual(saved["draft"]["shop"]["banners"]["new-year"]["photo"], name)
            preview = self.api("GET", "/preview/?banner=new-year").text
            self.assertIn("Pine &amp; &lt;roses&gt;", preview)
            self.assertIn('class="top"', preview)
            self.assertIn(name, preview)
            self.assertIn("<h1>winter-sale</h1>", self.api("GET", "/preview/?banner=unknown").text)
            self.assertEqual(self.guest.get("/assets/" + name).status_code, 404)
            self.assertIn("<h1>winter-sale</h1>", self.guest.get("/?banner=new-year").text)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE storefront_photos SET created_at='2001-01-01'")
            other = BytesIO()
            Image.new("RGB", (32, 24), "green").save(other, format="PNG")
            self.admin.post(self.base + "/photos", content=other.getvalue()).raise_for_status()
            self.api("POST", "/publish", {"revision": 4})
            self.assertNotIn(name, self.guest.get("/").text)
            clock.return_value = now.replace(day=26, hour=0, minute=0)
            self.assertIn(name, self.guest.get("/").text)
            self.assertIn("<h1>new-year</h1>", self.guest.get("/?banner=winter-sale").text)
            self.assertEqual(self.guest.get("/assets/" + name).status_code, 200)
            self.assertNotIn("banners", self.guest.get("/storefront.json").json()["shop"])
            draft["shop"]["banners"]["new-year"]["photo"] = "0"*32 + ".jpg"
            self.api("PUT", body={"revision": 5, "draft": draft}, status=400)
            draft["shop"]["banners"]["new-year"] = {}
            self.api("PUT", body={"revision": 5, "draft": draft})
            self.assertIn("assets/theme/flowers.jpg", self.api("GET", "/preview/").text)
            self.assertIn(name, self.guest.get("/").text)
            self.api("POST", "/publish", {"revision": 6})
            self.assertIn("assets/theme/flowers.jpg", self.guest.get("/").text)
            self.assertEqual(self.guest.get("/assets/" + name).status_code, 404)
            with patch.dict(os.environ, {"POS_STOREFRONT_ORIGIN": "https://unapproved.example"}):
                self.assertNotIn("banners", self.api("GET").json())
                self.assertEqual(self.guest.get("/assets/theme/flowers.jpg").status_code, 404)
            with patch.dict(os.environ, {"POS_STOREFRONT_DESIGN": "virginia-heritage"}):
                self.assertNotIn("banners", self.api("GET").json())
