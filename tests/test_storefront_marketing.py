"""Production-like decisions use synthetic orders. No external provider calls."""
from contextlib import closing
from io import BytesIO
import json
import os
import time
import unittest
from unittest.mock import patch

from PIL import Image
from app import storefront_marketing as marketing, receipt_printing
import test_storefront_seo


class Marketing(unittest.TestCase):
    def setUp(self):
        self.site = test_storefront_seo.SeoTest("runTest")
        self.addCleanup(self.site.doCleanups)
        self.site.setUp()
        self.pos = self.site.main
        self.site.draft["shop"].update(campaign_tracking=True, review_email=True, review_delay="2", review_qr=True)
        self.url = "https://g.page/r/example/review"
        self.site.draft.update(locations=[dict(name="Garden", review_store="1", review_url=self.url)],
                               areas=[dict(name="Garden")])
        self.site.publish()
        self.now = int(time.time())
        self.db = self.enterContext(closing(self.pos.get_rw()))
        self.db.execute("""UPDATE orders SET selling_location_id=1,detail_status='Order Received',
                           occasion='Birthday' WHERE entity_id=1""")
        self.db.commit()
        self.buyer = "buyer@example.org"
        self.tags = dict(source="google", medium="cpc", campaign="garden-delivery")

    def enroll(self):
        with self.db:
            marketing.capture(self.db, dict(review_consent="email", campaign_tags=self.tags), "quote", 1, self.now)
            marketing.on_sale(self.db, 1, "quote", {"sender_email":self.buyer,"recipient_email":"wrong@example.org"}, True)

    def status(self, value):
        with self.db:
            self.db.execute("UPDATE orders SET detail_status=? WHERE entity_id=1", (value,))

    def state(self):
        return dict(self.db.execute("SELECT * FROM storefront_reviews").fetchone())

    def test_delay_deduplication_and_opt_out(self):
        self.enroll()
        with self.db:
            marketing.enroll(self.db, 1, "email", self.buyer, self.now)
        self.assertEqual(self.db.execute("SELECT count(*) FROM storefront_reviews").fetchone()[0], 1)
        with patch("app.storefront_visitors.send") as send:
            marketing.process(self.pos, self.now)
            self.assertEqual(self.state()["state"], "waiting")
            self.status("Taken/Delivered")
            marketing.process(self.pos, self.now)
            marketing.process(self.pos, self.now+7199)
            send.assert_not_called()
            self.status("In Progress")
            marketing.process(self.pos, self.now+7200)
            self.assertEqual(self.state()["state"], "waiting")
            self.status("Delivered")
            marketing.process(self.pos, self.now+7201)
            marketing.process(self.pos, self.now+14401)
            marketing.process(self.pos, self.now+14500)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1], self.buyer)
            self.assertIn(self.url, send.call_args.args[-1])
        self.assertEqual(self.state()["state"], "submitted")
        self.assertFalse(self.state()["destination"])
        route = "/review-preferences/" + self.state()["token"]
        self.assertEqual(self.site.client.get(route).status_code, 200)
        self.assertFalse(self.db.execute("SELECT 1 FROM storefront_review_optouts").fetchone())
        self.assertEqual(self.site.client.post(route).status_code, 200)
        self.assertTrue(self.db.execute("SELECT 1 FROM storefront_review_optouts").fetchone())

    def test_no_consent_wrong_store_and_sympathy(self):
        self.assertIn('name="review_consent"', self.site.client.get("/checkout/").text)
        self.assertIn('data-campaign-tracking', self.site.client.get("/").text)
        with self.db:
            marketing.capture(self.db, {"review_consent":"email"}, "other", 2, self.now)
            marketing.capture(self.db, {"review_consent":"sms"}, "disabled", 1, self.now)
            marketing.on_sale(self.db, 1, "missing", {"sender_email":self.buyer}, True)
            self.db.execute("UPDATE orders SET occasion='Sympathy and Funeral' WHERE entity_id=1")
            marketing.on_sale(self.db, 1, "", dict(pos_review_consent="email", sender_email=self.buyer), False)
        self.assertFalse(self.db.execute("SELECT 1 FROM storefront_reviews").fetchone())
        self.assertFalse(self.db.execute("SELECT 1 FROM storefront_sources").fetchone())

    def test_void_refund_optout_and_uncertain(self):
        self.enroll()
        self.status("Taken")
        with patch.object(marketing,"deliver",side_effect=TimeoutError()) as send:
            marketing.process(self.pos,self.now)
            marketing.process(self.pos,self.now+7201)
            marketing.process(self.pos,self.now+7202)
            self.assertEqual(self.state()["state"],"unconfirmed")
            send.assert_called_once()
        for sql in ["UPDATE orders SET detail_status='Cancelled'", "UPDATE orders SET detail_status='Taken',total_refunded=3"]:
            with self.db:
                self.db.execute("DELETE FROM storefront_reviews")
                self.db.execute(sql)
                marketing.enroll(self.db,1,"email",self.buyer,self.now)
            marketing.process(self.pos,self.now)
            self.assertEqual(self.state()["state"],"skipped")
        with self.db:
            marketing.opt_out(self.db,self.state()["token"],self.now)
            self.db.execute("DELETE FROM storefront_reviews")
            marketing.enroll(self.db,1,"email",self.buyer.upper(),self.now)
        self.assertFalse(self.db.execute("SELECT 1 FROM storefront_reviews").fetchone())

    def test_qr_and_mocked_sms(self):
        url = marketing.receipt_url(self.db, dict(entity_id=1,selling_location_id=1))
        self.assertEqual(url, self.url)
        self.assertFalse(marketing.receipt_url(self.db, dict(entity_id=1,selling_location_id=2)))
        self.assertFalse(marketing.review_url("https://g.page.evil.test/r/a/review"))
        self.assertFalse(marketing.review_url("https://g.page/r/x/review\x1b"))
        settings = dict(review_qr_url=url)
        with Image.open(BytesIO(receipt_printing.review_code(settings))) as im:
            self.assertLessEqual(im.width,384)
        self.assertIn(b"\x1dv0",receipt_printing.qr_commands(settings))
        self.assertFalse(receipt_printing.qr_commands({}))
        with patch.dict(os.environ, POS_REVIEW_TWILIO_SID="AC"+"1"*32, POS_REVIEW_TWILIO_TOKEN="fake",
                        POS_REVIEW_TWILIO_FROM="+18045550123"), patch("requests.post") as post:
            post.return_value.status_code = 201
            marketing.deliver(self.pos, dict(channel="sms", token="test",destination="+18045550125"),
                              dict(name="Garden",review_url=self.url), self.site.origin)
            self.assertIn("STOP",post.call_args.kwargs["data"]["Body"])
            self.assertFalse(post.call_args.kwargs["allow_redirects"])

    def test_sales_only_accepted_production_and_no_private_data(self):
        self.enroll()
        self.status("Taken/Delivered")
        with self.db:
            self.db.execute("UPDATE orders SET total_refunded=3.25")
            for key, env, status in [("quote","production","accepted"),("uat","uat","accepted"),
                                     ("ignored","production","rejected")]:
                self.db.execute("""INSERT INTO storefront_payment_sessions
                    (request_key, secret_hash, client_hash, created, expires, actor, location_id,
                     register_id, digest, checkout, amount_cents, environment)
                    VALUES(?,'x','x',?,0,1,1,1,'x','{}',2000,?)""",(key,self.now,env))
                self.db.execute("INSERT INTO web_order_decisions VALUES('card',?,?,'1','','',1,1)",(key,status))
            marketing.capture(self.db,dict(campaign_tags={**self.tags,"campaign":"private@example.org"}),"unused",1,self.now)
            self.assertEqual(self.db.execute("SELECT campaign FROM storefront_sources WHERE request_key='unused'").fetchone()[0],"")
        report = self.site.api("GET","/marketing").json()
        self.assertEqual(report["sales"],[dict(label="google / cpc / garden-delivery",accepted=1,completed=1,net_cents=1675)])
        self.assertNotIn(self.buyer, json.dumps(report))
        self.assertNotIn(self.state()["token"],json.dumps(report))
        self.assertNotEqual(self.site.client.get("/api/admin/storefront/marketing").status_code,200)
