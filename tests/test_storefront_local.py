"""Local shop profile, delivery page and guide coverage on a disposable store."""
from contextlib import closing
from io import BytesIO
import json
import re
import unittest
from PIL import Image

import test_storefront_seo


class LocalPages(unittest.TestCase):
    def setUp(self):
        self.shop = test_storefront_seo.SeoTest("runTest")
        self.addCleanup(self.shop.doCleanups)
        self.shop.setUp()
        self.api = self.shop.api
        self.client = self.shop.client
        self.draft = self.shop.draft
        self.draft["shop"].update(local_intro="Order <direct>", local_links="Ordering | /pages/guide/")
        self.draft["areas"] = [dict(name="Town", questions="Pickup? | Call & ask", local_links="Guide | /pages/guide/")]
        self.draft["locations"] = [dict(name="Main", city="Town", address="1 Garden", delivery_slug="town",
                                       weekly_hours="Mo 09:00-17:00", profile_url="https://maps.google.com/")]
        self.draft["pages"] = [dict(title="Guide", description="Ordering flowers", local_links="Town | /delivery/town/")]

    def test_home_and_town(self):
        self.shop.publish()
        home = self.client.get("/").text
        self.assertIn('class="local-home"', home)
        self.assertIn('href="delivery/town/"', home)
        self.assertIn("Order &lt;direct&gt;", home)
        town = self.client.get("/delivery/town/").text
        self.assertIn("Call &amp; ask", town)
        self.assertIn('href="../../locations/main/"', town)
        self.assertIn('href="../../delivery/town/"', self.client.get("/pages/guide/").text)
        self.assertIn('href="../../delivery/town/"', self.client.get("/locations/main/").text)

    def test_location_schema_and_images(self):
        f = BytesIO()
        Image.new("RGB", (32, 44)).save(f, "WEBP")
        name = self.shop.main.storefront.upload(self.shop.main, f.getvalue())["photo"]
        self.draft["locations"][0].update(photo=name, photo_alt="Our shop", gallery=[{"photo":name}])
        self.shop.publish()
        page = self.client.get("/locations/main/").text
        obj = json.loads(re.search(r'application/ld\+json">(.*?)</script>',page)[1])
        self.assertEqual(obj["openingHoursSpecification"][0]["dayOfWeek"], "Monday")
        self.assertEqual(obj["sameAs"], ["https://maps.google.com/"])
        self.assertEqual(obj["image"], [self.shop.origin+"/assets/"+name])
        self.assertIn(name, self.client.get("/sitemap.xml").text)
        self.assertIn('width="32" height="44"', page)
        self.assertEqual(self.client.get("/assets/"+name).status_code, 200)

    def test_bad_hours_and_private_links(self):
        place = self.draft["locations"][0]
        place["weekly_hours"] = "Mo 24:00-10:30"
        self.api("PUT", body={"revision":0,"draft":self.draft}, status=400)
        place["weekly_hours"] = ""
        self.draft["shop"]["local_links"] = "Sign in | /pos/"
        self.api("PUT", body={"revision":0,"draft":self.draft})
        self.api("POST", "/publish", body={"revision":1}, status=400)
