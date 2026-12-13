"""Visitor workflows on a disposable shop. All email is intercepted."""
from contextlib import closing
import json
import os
import unittest
from unittest.mock import patch

import test_locations
from app import storefront_visitors as visitors

real_send = visitors.send


class VisitorTest(unittest.TestCase):
    base = "/api/admin/storefront"
    email = "buyer@example.test"

    def setUp(self):
        f = test_locations.LocationTest("runTest")
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.pos, self.admin, self.guest = f.main, f.owner, f.client()
        self.enterContext(patch.dict(os.environ, POS_STOREFRONT_PUBLIC="1", POS_STOREFRONT_DESIGN="virginia-heritage"))
        self.send = self.enterContext(patch.object(visitors, "send"))
        self.smtp = self.enterContext(patch.object(self.pos.statement_email, "available", return_value=True))
        self.draft = {"shop":{"name":"Flowers", "email":"shop@example.test", "website_url":"https://shop.example.test",
                               "about":"Our team", "contact_form":True, "consultations":True, "order_history":True,
                               "inquiry_notices":True, "portfolio_url":"https://gallery.example.test/"},
                      "pages":[{"title":"Weddings","consultation_link":True}],
                      "areas":[{"name":"Hospital","kind":"facility"},{"name":"12345","kind":"zip"}]}

    def save(self):
        result = self.admin.put(self.base, json={"revision":0,"draft":self.draft})
        self.assertEqual(result.status_code, 200, result.text)

    def publish(self):
        self.save()
        for action, body in [("/publish", {"revision":1}), ("/activation", {"revision":2,"enabled":True})]:
            result = self.admin.post(self.base + action, json=body)
            self.assertEqual(result.status_code, 200, result.text)

    def post(self, action, **body):
        return self.guest.post("/website-visitor/" + action, json={"email":self.email, **body},
                               headers={"Origin":"https://pos.example.test"})

    def code(self):
        result = self.post("code")
        self.assertEqual(result.status_code, 200, result.text)
        import re
        code = re.search(r"\b[0-9]{8}\b", self.send.call_args.args[-1])[0]
        self.assertNotIn(code, result.text)
        return code

    def test_bloom_footer_newsletter_and_location_maps(self):
        self.draft["shop"].update(heritage_layout="bloom", footer_payments="Visa, Discover",
                                  instagram="https://example.test/photos", returns="Call us")
        self.draft["locations"] = [
            dict(name=city, city=city, region="VA", address=street, zip=postal, hours="Mon–Sat")
            for city, street, postal in [("King William", "527 Sharon Road", "23086"),
                                        ("West Point", "1302 Lee Street, Suite B", "23181")]]
        self.draft["areas"].extend(dict(name=city, region="VA", kind="town")
                                   for city in ("West Point", "King William", "Other"))
        self.publish()
        from urllib.parse import unquote
        for prefix in ("locations", "delivery"):
            for slug, address, other in [("king-william", "527 Sharon Road, King William, VA, 23086", "1302"),
                                         ("west-point", "1302 Lee Street, Suite B, West Point, VA, 23181", "527")]:
                path = f"/{prefix}/{slug}/"
                for result in (self.guest.get(path), self.admin.get(self.base + "/preview" + path)):
                    self.assertEqual(result.status_code, 200)
                    self.assertIn("frame-src https://www.google.com/maps", result.headers["content-security-policy"])
                    self.assertEqual(result.text.count("<iframe"), 1)
                    self.assertIn("maps?q=" + address, unquote(result.text))
                    self.assertIn("destination=" + address, unquote(result.text))
                    self.assertNotIn("maps?q=" + other, unquote(result.text))
        unrelated = self.guest.get("/delivery/other/")
        self.assertNotIn("<iframe", unrelated.text)
        self.assertNotIn("frame-src", unrelated.headers["content-security-policy"])
        self.assertNotIn("www.google.com/maps", self.guest.get("/checkout/").headers["content-security-policy"])
        contact = self.guest.get("/contact/").text
        for label in ("Store Hours", "Resources", "Newsletter", "Shopping Cart", "Sitemap", "Copyright",
                      "Visa", "Discover", "Returns", 'data-visitor="newsletter"', 'data-visitor="contact"'):
            self.assertIn(label, contact)
        self.assertNotIn("Apple Pay", contact)
        self.assertIn("fieldset disabled", self.admin.get(self.base + "/preview/").text)
        self.assertEqual(self.post("newsletter").status_code, 400)
        self.assertEqual(self.post("newsletter", consent="subscribe", email="bad").status_code, 400)
        self.assertEqual(self.post("newsletter", consent="subscribe").status_code, 200)
        row = self.admin.get(self.base + "/inquiries").json()["rows"][0]
        self.assertEqual(row["kind"], "newsletter")
        self.assertEqual(row["details"]["email"], self.email)
        self.assertNotIn(self.email, self.guest.get("/").text)

    def test_footer_signup_can_be_disabled(self):
        self.draft["shop"].update(heritage_layout="bloom", newsletter_mode="off")
        self.publish()
        self.assertNotIn('data-visitor="newsletter"', self.guest.get("/").text)
        self.assertEqual(self.post("newsletter", consent="subscribe").status_code, 404)

    def test_formatted_pages_round_trip_and_safe_render(self):
        self.draft["shop"].update(heritage_layout="bloom", about_html=(
            '<h2 onclick="bad()">Our family</h2><p style="text-align:center;color:red">'
            '<b>Welcome</b> &amp; enjoy <a href="https://example.test/gallery">photos</a></p>'),
            returns_html="<ul><li>Call first</li></ul>")
        self.draft["pages"][0]["description_html"] = (
            '<h3>Events</h3><img src=x onerror=bad()><iframe src="https://evil.test"></iframe>'
            '<a href="java&#115;cript:bad()">Unsafe</a><ol><li><em>Roses</em></li></ol>')
        self.publish()
        saved = self.admin.get(self.base).json()["draft"]
        self.assertIn("Our family", saved["shop"]["about"])
        self.assertNotIn("<h2>", saved["shop"]["about"])
        self.assertIn('class="align-center"', saved["shop"]["about_html"])
        for client, prefix in ((self.guest, ""), (self.admin, self.base + "/preview")):
            about = client.get(prefix + "/about/").text
            self.assertIn("<h2>Our family</h2>", about)
            self.assertIn('<a href="https://example.test/gallery">photos</a>', about)
            self.assertNotIn("onclick=", about)
            page = client.get(prefix + "/pages/weddings/").text
            self.assertIn("<ol><li><em>Roses</em></li></ol>", page)
            for bad in ("javascript:", "onerror=", "evil.test", "<iframe"):
                self.assertNotIn(bad, page)
            self.assertIn("<li>Call first</li>", client.get(prefix + "/policies/returns/").text)

    def test_checkout_heading_and_configured_payment_marks(self):
        methods = ["Visa", "Mastercard", "American Express", "Discover", "Google Pay", "Apple Pay"]
        self.draft["shop"].update(heritage_layout="bloom", footer_payments=", ".join(methods + ["Cash"]))
        self.publish()
        page = self.guest.get("/checkout/").text
        self.assertIn("<h2>Order details</h2>", page)
        self.assertNotIn("Request your order", page)
        for method in methods:
            self.assertIn(f'role="img" aria-label="{method}"', page)
        self.assertIn("<span>Cash</span>", page)
        dialog = page.split('<template id="storefront-payment">')[1].split("</template>")[0]
        for method in methods[:4]:
            self.assertIn(f'role="img" aria-label="{method}"', dialog)
        for method in ("Google Pay", "Apple Pay", "Cash"):
            self.assertNotIn(method, dialog)

    def test_card_entry_uses_the_published_brand_and_filters_configured_cards(self):
        from app import storefront_pages
        shop = {"name": "Rose & Lily <Studio>", "logo": "a" * 32 + ".webp",
                "footer_payments": "Master Card, Amex, American Express, Cash"}
        dialog = storefront_pages.checkout_payment(shop, "/checkout/")
        self.assertIn("Rose &amp; Lily &lt;Studio&gt;", dialog)
        self.assertIn('../assets/' + shop["logo"], dialog)
        self.assertEqual(dialog.count('role="img"'), 2)
        self.assertIn('aria-label="Mastercard"', dialog)
        self.assertIn('aria-label="American Express"', dialog)
        self.assertNotIn("Cash", dialog)
        shop.update(logo="https://example.test/logo.png", footer_payments="")
        default = storefront_pages.checkout_payment(shop, "/checkout/")
        self.assertNotIn("<img", default)
        self.assertEqual(default.count('role="img"'), 4)
        shop.update(footer_payments="Apple Pay, Cash")
        self.assertNotIn("payment-cards", storefront_pages.checkout_payment(shop, "/checkout/"))

    def test_map_overrides_and_footer_configuration(self):
        self.draft["shop"].update(heritage_layout="bloom", footer_link_1="page:weddings",
                                  footer_label_1="Plan your day", footer_link_5="off", footer_credit="off")
        self.draft["locations"] = [dict(name="Studio", city="Town", address="Main", map_mode="store",
                                       map_query="37.1,-77.2", map_zoom="18", directions_url="https://example.test/route"),
                                   dict(name="Office", city="Other", address="Side", map_mode="off")]
        self.draft["areas"].append(dict(name="Town", kind="town"))
        self.publish()
        page = self.guest.get("/locations/studio/").text
        self.assertIn("q=37.1%2C-77.2&amp;z=18", page)
        self.assertIn('href="https://example.test/route"', page)
        self.assertIn("Plan your day", page)
        self.assertNotIn(">Admin</a>", page)
        self.assertNotIn("bf-credit", page)
        self.assertIn("Contact us about payment options", page)
        self.assertNotIn("<iframe", self.guest.get("/locations/office/").text)
        self.assertNotIn("<iframe", self.guest.get("/delivery/town/").text)

    def test_opt_in_preview_sitemap_and_contact(self):
        self.publish()
        self.assertIn("fieldset disabled", self.admin.get(self.base+"/preview/contact/").text)
        self.assertIn('data-visitor="consultation"', self.guest.get("/request-a-consultation/").text)
        self.assertIn("Request a consultation", self.guest.get("/pages/weddings/").text)
        self.assertIn("Facilities and venues", self.guest.get("/delivery/").text)
        self.assertIn("ZIP codes", self.guest.get("/delivery/").text)
        self.assertIn("gallery.example.test", self.guest.get("/sitemap/").text)
        self.assertIn("noindex", self.guest.get("/customer/account/").headers["X-Robots-Tag"])
        self.assertNotIn("/customer/account/", self.guest.get("/sitemap.xml").text)
        bad = self.guest.post("/website-visitor/contact", json={}, headers={"Origin":"https://other.test"})
        self.assertEqual(bad.status_code, 403)
        self.assertEqual(self.post("contact", name="Bot", message="spam", website="spam").status_code, 400)
        self.assertEqual(self.post("consultation", name="A", message="Hi", date="invalid").status_code, 400)
        result = self.post("consultation", name="A", message="Private note", date="2030-05-12", guests="45")
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.send.call_args.args[1], "shop@example.test")
        self.assertNotIn("Private note", str(self.send.call_args))
        self.assertNotIn("Private note", self.guest.get("/storefront.json").text)
        url = self.base + "/inquiries"
        self.assertEqual(self.guest.get(url).status_code, 403)
        row = self.admin.get(url).json()["rows"][0]
        self.assertEqual(row["details"]["guests"], "45")
        self.assertEqual(row["notice"], "sent")
        self.admin.post(url+"/"+row["id"], json={"closed":True})
        self.assertEqual(self.admin.get(url).json()["rows"], [])
        self.assertEqual(len(self.admin.get(url+"?closed=true").json()["rows"]), 1)
        self.send.side_effect = OSError("offline")
        self.assertEqual(self.post("contact", name="A", message="Hello").status_code, 200)
        self.assertEqual(self.admin.get(url).json()["rows"][0]["notice"], "failed")

    def test_off_and_smtp_required(self):
        self.smtp.return_value = False
        self.save()
        self.assertEqual(self.admin.post(self.base+"/publish",json={"revision":1}).status_code, 400)
        self.assertNotEqual(self.post("code").status_code, 200)
        self.send.assert_not_called()

    def test_disabled_services_are_absent_even_on_live_site(self):
        self.draft["shop"].update(contact_form=False, consultations=False, order_history=False)
        self.publish()
        self.assertNotIn("data-visitor", self.guest.get("/contact/").text)
        self.assertEqual(self.guest.get("/customer/account/").status_code, 404)
        self.assertEqual(self.post("code").status_code, 404)
        self.assertEqual(self.post("contact", name="A", message="Hello").status_code, 404)

    def test_verified_history_is_private_single_use_and_withdrawable(self):
        self.publish()
        url = self.base + "/history"
        row = dict(reference="K100",email=self.email.upper(),ordered="2025-01-01",summary="Roses")
        other = dict(row, reference="K101",email="other@example.test",summary="Private order")
        self.assertEqual(self.guest.post(url,json={"rows":[row]}).status_code, 403)
        self.assertEqual(self.admin.post(url,json={"rows":[row,other]}).json()["added"], 2)
        self.assertEqual(self.admin.post(url,json={"rows":[row]}).json()["added"], 0)
        self.assertEqual(self.admin.post(url,json={"rows":[dict(row,reference="rollback"),dict(row,email=other["email"])]}).status_code,400)
        with closing(self.pos.get_rw()) as db, db:
            db.execute("INSERT INTO storefront_requests VALUES (?,?,?,?,?,'new',NULL)",
                       ("a"*32, "digest", "client", "2025-04-01", json.dumps({"email":self.email,"message":"Secret note"})))
        code = self.code()
        self.assertEqual(self.post("verify", email=other["email"], code=code).status_code, 400)
        result = self.post("verify", code=code)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertIn("Roses", result.text)
        self.assertIn("Received", result.text)
        for private in ("Secret note","Private order","rollback",self.email):
            self.assertNotIn(private, result.text)
        self.assertEqual(self.post("verify",code=code).status_code, 400)
        self.assertEqual(self.admin.post(url+"/withdraw",json={"reference":"K100"}).status_code, 200)
        self.assertNotIn("Roses", self.post("verify",code=self.code()).text)

    def test_expiry_attempt_limit_and_throttle(self):
        self.publish()
        unknown = self.post("code", email="unknown@example.test")
        self.assertEqual(unknown.status_code, 200)
        self.send.assert_not_called()
        row = dict(reference="K100",email=self.email,ordered="2025-01-01",summary="Flowers")
        self.admin.post(self.base + "/history", json={"rows":[row]})
        code = self.code()
        self.assertEqual(self.post("code", email="unknown@example.test").json(), unknown.json())
        with closing(self.pos.get_rw()) as db, db:
            self.assertNotEqual(db.execute("SELECT digest FROM storefront_codes").fetchone()[0],code)
            db.execute("UPDATE storefront_codes SET expires=0")
        self.assertEqual(self.post("verify",code=code).status_code,400)
        code = self.code()
        for _ in range(5):
            self.assertEqual(self.post("verify",code="wrong").status_code,400)
        self.assertEqual(self.post("verify",code=code).status_code,400)
        self.code()
        self.code()
        self.assertEqual(self.post("code").status_code,429)

    def test_relay_builds_plain_message_and_reserves_shared_budget(self):
        relay = dict(smtp_host="mail.example.test", smtp_from_name="Flowers",
                     smtp_from_address="shop@example.test", smtp_reply_to="")
        with patch.object(visitors.statement_email, "configuration", return_value=(relay, "")), \
                patch.object(visitors.smtp_relay, "connected") as connect:
            real_send(self.pos, self.email, "order history code", "One-time code")
            message = connect.return_value.__enter__.return_value.send_message.call_args.args[0]
            self.assertEqual(str(message["To"]), self.email)
            self.assertEqual(message.get_content().strip(), "One-time code")
            with closing(self.pos.get_db()) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM smtp_send_attempts").fetchone()[0], 1)

    def test_saved_draft_reports_broken_destinations_before_publish(self):
        self.draft["redirects"] = [{"old":"/old-page", "new":"/pages/missing/"}]
        self.save()
        report = self.admin.get(self.base + "/check").json()
        self.assertEqual(report["links"], 1)
        self.assertIn("/pages/missing/", " ".join(report["issues"]))
        self.assertIn("Hospital", " ".join(report["warnings"]))
        self.assertEqual(self.admin.post(self.base+"/publish", json={"revision":1}).status_code, 400)
