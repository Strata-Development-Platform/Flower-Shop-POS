import json
import os
import unittest
from contextlib import closing, nullcontext
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import test_storefront
from app import storefront_pages, storefront_schedule as schedule, storefront_payments as payments


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,24,11,30,tzinfo=ZoneInfo("America/New_York"))
        self.cfg = schedule.defaults()
        self.cfg.update(enabled=True, timer=True, substitutions=True, exceptions=[
            dict(self.cfg["week"][0], name="Christmas", first="2026-12-25", last="2026-12-26",
                 mode="closed", notice="Merry Christmas", announce=2, annual=True)])
        self.cfg = schedule.clean(self.cfg)
        self.enterContext(patch.object(schedule,"configuration",return_value=self.cfg))
        self.enterContext(patch.object(schedule,"products",return_value=[{"sku":"R","slug":"roses","title":"Roses"}]))

    def required(self, day="2026-12-24", pickup="", now=None):
        body = dict(delivery_date=day, pickup_time=pickup, items=[dict(product_slug="roses")],
                    order_type="Website / Pickup" if pickup else "Website / Delivery")
        return schedule.required(None,1,body,now or self.now)

    def test_scheduled_banner(self):
        rule = self.cfg["exceptions"][0]
        rule.update(first="2026-12-24", last="2026-12-25", name="Christmas Eve and Christmas Day", notice="")

        def banner(stores):
            data = dict(products=[], locations=[])
            with patch.object(schedule, "clock", return_value=self.now):
                schedule.decorate(None, data, stores)
            return storefront_pages.schedule_notice(data["_notices"][0])

        stores = [dict(id=1, name="A & B")]
        notice = banner(stores)
        self.assertIn('>Closed</span>', notice)
        self.assertIn('>Christmas Eve and Christmas Day</strong>', notice)
        self.assertIn('<time datetime="2026-12-24">Thu, Dec 24</time> – <time datetime="2026-12-25">Fri, Dec 25</time>', notice)
        self.assertIn('>Order online for another available date.</div>', notice)
        self.assertNotIn("A &amp; B", notice)
        self.assertNotIn("flower-notice-hours", notice)

        rule.update(name="<Holiday>", last=rule["first"], mode="pickup", notice="Come by <noon>")
        notice = banner(stores + [dict(id=2, name="C")])
        self.assertEqual(notice.count("<time "), 1)
        self.assertIn("A &amp; B", notice)
        self.assertIn("&lt;Holiday&gt;", notice)
        self.assertIn("Come by &lt;noon&gt;", notice)
        self.assertEqual(notice.count("Pickup only"), 1)
        self.assertIn("9:00 AM – 5:00 PM", notice)
        self.assertNotIn("another available date", notice)
        rule.update(mode="both", notice="")
        notice = banner(stores)
        self.assertIn(">Special hours</span>", notice)
        self.assertNotIn("flower-notice-message", notice)

    def test_holiday_weekend_and_cutoff(self):
        self.assertIn("Monday, December 28",self.required()["same_day"])
        self.assertIn("substitution",self.required())
        for day in ("2026-12-25","2026-12-26","2026-12-27"):
            for pickup in ("","12:00"):
                with self.assertRaisesRegex(ValueError,"available"):
                    self.required(day,pickup)
        self.assertEqual(set(self.required("2026-12-28")),{"substitution"})
        with self.assertRaisesRegex(ValueError,"cutoff"):
            self.required(now=self.now.replace(hour=14,minute=0))
        self.cfg["policy"]="best"
        self.assertIn("same_day",self.required(now=self.now.replace(hour=15)))
        with self.assertRaisesRegex(ValueError,"cutoff"):
            self.required(now=self.now.replace(hour=17))
        self.cfg["policy"]="advance"
        with self.assertRaisesRegex(ValueError,"cutoff"):
            self.required()
        self.assertNotIn("2027-12-25",schedule.availability(self.cfg,self.now.replace(year=2027))["calendar"])

    def test_pickup_and_special_hours(self):
        self.assertEqual(set(self.required(pickup="12:30")),{"substitution"})
        for value in ("08:59","12:29","17:00"):
            with self.assertRaises(ValueError):
                self.required(pickup=value)
        self.cfg["exceptions"][0]["mode"]="pickup"
        self.assertIn("substitution",self.required("2026-12-25","10:00"))
        with self.assertRaises(ValueError):
            self.required("2026-12-25")
        self.cfg["exceptions"][0]["mode"]="delivery"
        with self.assertRaises(ValueError):
            self.required("2026-12-25","10:00")
        self.assertIn("Friday, December 25",self.required()["same_day"])

    def test_eligibility_and_overlaps(self):
        self.cfg["scope"]="designer"
        self.assertNotIn("substitution",self.required())
        self.assertTrue(schedule.applies(self.cfg,{"title":"Designer’s Choice · Autumn"}))
        indexed = list(schedule.catalog_rules({
            "collections":[{"id":"design","name":"Designer’s Choice"}],
            "products":[{"title":"Seasonal Roses","category_ids":["design"]},
                        {"title":"Roses","collection":"Designer’s Choice","category_ids":[]}]}))
        self.assertTrue(schedule.applies(self.cfg, indexed[0]))
        self.assertFalse(schedule.applies(self.cfg, indexed[1]))
        self.assertFalse(schedule.applies(self.cfg,{"title":"Designer’s Choice", "checkout_addon":True}))
        self.cfg.update(scope="selected",products=["R"])
        self.assertIn("substitution",self.required())
        self.cfg["exceptions"].append(dict(self.cfg["exceptions"][0],annual=False, first="2027-12-24",last="2027-12-25"))
        with self.assertRaisesRegex(ValueError,"overlap"):
            schedule.clean(self.cfg)

    def test_each_acknowledgment_must_be_true_and_current(self):
        body=dict(delivery_date="2026-12-24",items=[dict(product_slug="roses")],order_type="Website / Delivery")
        accepted={key:dict(checked=True,text=text) for key,text in self.required().items()}
        with patch.object(schedule,"clock",return_value=self.now):
            for bad in ({}, {"same_day":accepted["same_day"]}, {"substitution":accepted["substitution"]},
                        dict(accepted,same_day=dict(checked=True,text="old wording")),
                        dict(accepted,substitution=dict(accepted["substitution"],checked=1))):
                with self.assertRaises(ValueError):
                    schedule.record(None,1,body,{"acknowledgments":bad})
            schedule.record(None,1,body,{"acknowledgments":accepted})
            schedule.recheck(None,1,body)
            self.cfg.update(substitution_text="Changed policy")
            with self.assertRaisesRegex(ValueError,"policies changed"):
                schedule.recheck(None,1,body)


class WebsiteScheduleIntegration(unittest.TestCase):
    def setUp(self):
        shop=test_storefront.StorefrontTest("runTest")
        self.addCleanup(shop.doCleanups)
        shop.setUp()
        self.shop=shop
        shop.insert_products()
        _, uid, _ = shop.fixture.add_staff("web-schedule",[(1,"sales")])
        self.enterContext(patch.dict(os.environ, POS_STOREFRONT_PUBLIC="1",
            POS_CARDPOINTE_STOREFRONT_STAFF=str(uid), POS_CARDPOINTE_STOREFRONT_REGISTER="1"))
        shop.api("PUT",body={"revision":0,"draft":{"shop":{"name":"Schedule test","phone":"8045550101","website_url":"https://shop.example.test"},
            "locations":[{"name":"Main","review_store":"1"}],
            "products":[{"sku":"VASE","fn_id":"public-internal-reference","availability":"available"}]}})
        shop.api("POST","/publish",{"revision":1})
        shop.api("POST","/activation",{"revision":2,"enabled":True})
        self.url="/api/admin/storefront/schedule"
        self.model=shop.admin.get(self.url).json()
        self.store=self.model["stores"][0]
        self.cfg=self.store["schedule"]
        self.cfg.update(enabled=True,substitutions=True,timer=True)
        self.cfg["week"]=[self.cfg["week"][0].copy() for _ in range(7)]
        self.today=datetime.now(ZoneInfo(self.store["zone"])).date()
        self.tomorrow=(self.today+timedelta(days=1)).isoformat()

    def save(self):
        result=self.shop.admin.put(self.url,json={"targets":{"1":self.store["revision"]},"schedule":self.cfg})
        self.assertEqual(result.status_code,200,result.text)
        self.store=result.json()["stores"][0]

    def test_schedule_in_settings_and_site(self):
        self.assertIn(self.shop.guest.get(self.url).status_code,(401,403))
        old=self.store["revision"]
        self.cfg["exceptions"]=[dict(self.cfg["week"][0],name="Holiday",mode="closed",annual=False,
            announce=0,first=str(self.today),last=str(self.today),notice="Closed <today>")]
        self.save()
        self.assertEqual(self.shop.admin.put(self.url,json={"targets":{"1":old},"schedule":self.cfg}).status_code,400)
        home=self.shop.guest.get("/").text
        self.assertIn("Closed &lt;today&gt;",home)
        self.assertIn("specialOpeningHoursSpecification",home)
        self.assertIn("Closed &lt;today&gt;",self.shop.guest.get("/checkout/").text)
        self.assertIn("Our designers",self.shop.guest.get("/products/garden-vase/").text)
        context=self.shop.guest.get("/checkout/payment/context").json()
        self.assertEqual(set(context["schedules"]),{"1"})
        self.assertNotIn(str(self.today),context["schedules"]["1"]["calendar"])
        self.assertIn(self.tomorrow,context["schedules"]["1"]["calendar"])

    def test_no_payment_before_acceptance_or_after_closure_then_recovery(self):
        main=self.shop.main
        gateway=Mock(merchant_id="123",base="https://example.cardconnect.com/cardconnect/rest/")
        gateway.authorize.return_value={"merchid":"123","retref":"000000000001"}
        gateway.inquire.side_effect=lambda ref:{"merchid":"123","retref":ref,"respstat":"A",
            "orderid":gateway.authorize.call_args.kwargs["order_id"],
            "amount":f"{gateway.authorize.call_args.kwargs['cents']/100:.2f}","setlstat":"Queued for Capture"}
        self.enterContext(patch.object(payments,"enabled",return_value=True))
        self.enterContext(patch.object(main,"production_payment_guard",return_value=None))
        self.enterContext(patch.object(main,"production_gateway",return_value=gateway))
        self.enterContext(patch.object(main.cardpointe_settings,"lock",return_value=nullcontext()))
        for key in ("cardpointe_production_enabled","cardpointe_storefront_enabled","cardpointe_storefront_attempt_allowed"):
            self.enterContext(patch.object(main,key,return_value=True))
        self.save()
        cart=dict(items=[dict(product="garden-vase",size=-1,variant="",quantity=1,unit_cents=5525)],
            name="Fixture Buyer",email="fixture@example.test",phone="8045550182",billing_address="19 Garden Lane, Sample VA 23181",
            billing_street="19 Garden Lane",billing_city="Sample",billing_state="VA",billing_postal="23181",
            fulfillment="pickup",date=self.tomorrow,time="12:00")
        def post(path,data):
            return self.shop.guest.post("/checkout/payment/"+path,json=data,headers={"Origin":"https://pos.example.test"})
        self.assertEqual(post("quote",cart).status_code,400)
        cart["acknowledgments"]={"substitution":{"text":self.cfg["substitution_text"],"checked":True}}
        def quote():
            result=post("quote",cart)
            self.assertEqual(result.status_code,200,result.text)
            return {key:result.json()[key] for key in ("request_key","secret")}
        card=dict(token="9000000000000000",expiry="1230")
        key=quote()
        closed=dict(self.cfg["week"][0],name="Holiday",mode="closed",annual=False,announce=0,
                    first=self.tomorrow,last=self.tomorrow,notice="")
        self.cfg["exceptions"]=[closed]
        self.save()
        self.assertTrue(post("submit",{**key,**card}).json()["schedule_changed"])
        self.assertEqual(post("quote",cart).status_code,400)
        gateway.authorize.assert_not_called()
        self.cfg["exceptions"]=[]
        self.save()
        key=quote()
        result=post("submit",{**key,**card})
        self.assertEqual(result.status_code,200,result.text)
        self.cfg["exceptions"]=[closed]
        self.save()
        self.assertEqual(post("submit",{**key,**card}).status_code,200)
        receipt=post("receipt",key).json()
        self.assertIn(self.cfg["substitution_text"],payments.receipt_text(receipt))
        accepted=self.shop.admin.post("/api/web-orders/card/"+key["request_key"],json={"action":"accept"})
        self.assertEqual(accepted.status_code,200,accepted.text)
        with closing(main.get_db()) as db:
            eid=db.execute("SELECT order_id FROM web_order_decisions WHERE request_key=?",(key["request_key"],)).fetchone()[0]
        self.assertEqual(main.order_detail(eid)["website_acknowledgments"],receipt["acknowledgments"])
        gateway.authorize.assert_called_once()
