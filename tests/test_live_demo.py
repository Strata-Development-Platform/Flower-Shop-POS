"""Exercise a disposable demo through the same publication, cart and staff APIs as a hosted shop."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from app import demo, demo_customers, staff, storefront, storefront_pages, storefront_themes
from src import live_demo


class LiveDemoTest(unittest.TestCase):
    def test_demo_designs_are_private_and_keep_core_purchasing(self):
        from src.validate_storefront_theme import PageCheck

        designs = dict(storefront.demo_themes())
        self.assertEqual(list(designs), [
            "magnolia-market", "petal-pop", "still-life", "silk-and-pearl",
            "storybook-garden", "form-and-field", "citrus-coast", "flower-press",
        ])
        self.assertTrue(designs.keys().isdisjoint(storefront_themes.BUNDLED))
        with self.assertRaises(ValueError):
            storefront_themes.load_demo("virginia-heritage")
        with TemporaryDirectory() as temp, closing(sqlite3.connect(live_demo.create_shop(temp))) as db:
            data = json.loads(db.execute("SELECT published FROM storefront").fetchone()[0])
            paths = storefront_pages.routes(data)
            for key in designs:
                bar = demo.theme_bar(designs, key, "", "", "fixture")[1]
                # The demo ignores the host theme directory, including matching custom names.
                with patch.dict(os.environ, POS_STOREFRONT_THEME_DIR=temp):
                    with self.assertRaises(ValueError):
                        storefront_themes.load(key)
                    for path, (section, item) in paths.items():
                        if section == "products" and item["slug"] not in {"roses", "box-of-chocolates"}:
                            continue
                        with self.subTest(key=key, path=path):
                            html, mime = storefront_pages.render(data, path, design=key, demo_bar=bar)
                            self.assertEqual(mime, "text/html")
                            self.assertIn(f'data-storefront-design="{key}"', html)
                            self.assertIn('aria-label="Shop by occasion"', html)
                            self.assertIn('data-bloom-count', html)
                            self.assertIn('aria-label="Store policies"', html)
                            self.assertNotIn("virginia-heritage", html)
                            self.assertNotIn("Briar Glen", html)
                            self.assertIn("1692 Carolina Ave", html)
                            self.assertIn("Orangeburg, SC 29115", html)
                            self.assertNotIn("storefront-payment.js", html)
                            self.assertEqual("live-demo-checkout.js" in html, section == "checkout")
                            parser = PageCheck()
                            parser.feed(html)
                            self.assertEqual((parser.main, parser.h1), (1, 1))
                            self.assertEqual(parser.add, {"products": 1, "checkout": 4}.get(section, 0))
                            self.assertEqual(parser.checkout, int(section == "checkout"))
                            if section == "home":
                                self.assertEqual(html.count('class="product-card"'), 4)
                                for group in data["collections"]:
                                    self.assertIn(f'href="collections/{group["slug"]}/"', html)
                                for page in data["pages"]:
                                    self.assertIn(f'href="pages/{page["slug"]}/"', html)

    def test_complete_published_catalog(self):
        with TemporaryDirectory() as temp:
            path = live_demo.create_shop(temp)
            with self.assertRaises(FileExistsError):
                live_demo.create_shop(temp)
            with closing(sqlite3.connect(path)) as db:
                db.row_factory = sqlite3.Row
                self.assertTrue(demo.live_sample(db))
                self.assertTrue(storefront.live_enabled(db))
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                data = json.loads(db.execute("SELECT published FROM storefront").fetchone()[0])
                photos = {r[0] for r in db.execute("SELECT name FROM storefront_photos")}
                catalog = {r["sku"]: r for r in db.execute("SELECT * FROM catalog")}
                self.assertEqual(len(catalog), 184)
                self.assertEqual({p["sku"] for p in data["products"]}, set(catalog))
                self.assertEqual(len({p["title"] for p in data["products"]}), len(catalog))
                self.assertEqual(len(data["collections"]), 15)
                self.assertTrue({"Arrangements", "Designer's Choice", "Sympathy and Funeral", "Love",
                                 "Just Because", "Thinking of You", "Get Well", "Birthday"}.issubset(
                                     {group["name"] for group in data["collections"]}))
                extras = {"box-of-chocolates", "celebration-balloons", "stuffed-teddy-bear", "satin-bow"}
                self.assertEqual(set(data["checkout_addon_products"]), extras)
                for group in data["collections"]:
                    with self.subTest(collection=group["name"]):
                        listing = storefront_pages.listing_page(data, "collections", group, "available=1")
                        products = listing["products"]
                        self.assertEqual(len({p["photo"] for p in products}), len(products))
                        self.assertEqual(len([p for p in products if not p["checkout_addon"]]), 12)
                        self.assertGreaterEqual(sum("Designer's Choice" in p["title"] for p in products), 2)
                        for item in products:
                            self.assertEqual(catalog[item["sku"]]["category"], group["name"])
                            self.assertIn(item["photo"], photos)
                            self.assertTrue(item["photo_alt"])
                            self.assertGreater(len(item["description"]), 100)
                            choices = storefront_pages.price_choices(item)
                            self.assertEqual([c[1] for c in choices], ["Standard", "Deluxe", "Premium"])
                            self.assertEqual(choices[0][2], item["price_cents"])
                            self.assertTrue(0 < choices[0][2] < choices[1][2] < choices[2][2])
                            self.assertEqual(set(item["addon_products"]), set() if item["checkout_addon"] else extras)
                            self.assertTrue(storefront_pages.online_orderable(item))

    def test_local_accounts_tickets_and_delivery_proofs(self):
        places = demo_customers.destinations()
        self.assertGreaterEqual(len(places), 180)
        for site in places.values():
            self.assertTrue(site.within_range(), site)
            self.assertRegex(site.postal, r"^29[0-9]{3}$")
            self.assertRegex(site.street, r"^[0-9]+ ")
        self.assertFalse(demo_customers.Address("1 Far Rd", "Far", "29115", 34, -81, 2, 2).within_range())
        self.assertFalse(demo_customers.Address("1 Near Rd", "Near", "29115", 33.51, -80.86, 2, 25.1).within_range())

        with TemporaryDirectory() as temp, closing(sqlite3.connect(live_demo.create_shop(temp))) as db:
            db.row_factory = sqlite3.Row
            for settings in [dict(db.execute("SELECT key,value FROM settings")),
                             *(json.loads(r[0]) for r in db.execute("SELECT settings FROM locations"))]:
                self.assertEqual((settings["shop_addr1"], settings["shop_addr2"]),
                                 ("1692 Carolina Ave", "Orangeburg, SC 29115"))
            self.assertEqual({r[0] for r in db.execute("SELECT dest_zip FROM delivery_charge_zip")},
                             {a.postal for a in places.values()})
            customers = list(db.execute("SELECT * FROM customers ORDER BY customer_id"))
            self.assertEqual(len({r["billing_raw"] for r in customers}), 180)
            by_name = {r["name"]: r["shipping_raw"] for r in customers}
            default = dict(db.execute("SELECT owner_id,raw FROM addresses WHERE kind='customer_default'"))
            for r in customers:
                place = places[r["billing_raw"]]
                self.assertEqual(place.raw, r["shipping_raw"])
                self.assertEqual(place.raw, default[str(r["customer_id"])])
                self.assertEqual((r["street"], r["city"], r["state"], r["zip"]),
                                 (place.street, place.city, "SC", place.postal))
            for row in db.execute("SELECT * FROM orders"):
                self.assertEqual(row["billing_addr_raw"], by_name[row["customer_name"]])
                if "Delivery" in row["order_type"] or row["order_type"] == "Wire Out":
                    self.assertEqual(row["shipping_addr_raw"], by_name[row["shipping_name"]])
                    site = places[row["shipping_addr_raw"]]
                    self.assertIn(site.raw, row["recipient_text"])
                    if "Delivery" in row["order_type"]:
                        self.assertEqual(row["estimated_round_trip_miles"], site.round_trip)
                else:
                    self.assertIsNone(row["shipping_addr_raw"])
            for row in db.execute("""SELECT o.shipping_addr_raw, l.latitude, l.longitude, d.actual_miles
                                     FROM delivery_log_proof p JOIN orders o USING(entity_id)
                                     JOIN delivery_assignments d USING(entity_id,driver_id)
                                     LEFT JOIN delivery_log_delivery_locations l USING(entity_id,driver_id)"""):
                site = places[row["shipping_addr_raw"]]
                self.assertEqual((row["latitude"], row["longitude"], row["actual_miles"]),
                                 (site.latitude, site.longitude, site.outbound))

    def test_reset_uses_fresh_files_and_never_inherits_a_customer_database(self):
        self.assertEqual(live_demo.HOUR, 3600)
        stop = Event()
        directories, generations, workers, sessions = [], [], [], []
        address_sets = []

        def launch(command, *, cwd, env):
            self.assertEqual(env["POS_DEMO"], "live")
            self.assertNotIn("POS_CARDPOINTE_CONFIG", env)
            directory = Path(env["POS_DB"]).parent
            self.assertEqual(Path(env["POS_SECRET"]).parent, directory)
            if directories:
                self.assertFalse(directories[-1].exists())
                self.assertNotEqual(directory, directories[-1])
                stop.set()
            directories.append(directory)
            with closing(sqlite3.connect(env["POS_DB"])) as db, db:
                db.row_factory = sqlite3.Row
                generations.append(db.execute("SELECT v FROM meta WHERE k='live_demo_id'").fetchone()[0])
                address_sets.append([r[0] for r in db.execute("SELECT billing_raw FROM customers ORDER BY customer_id")])
                self.assertGreater(db.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 800)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM customers").fetchone()[0], 180)
                self.assertGreaterEqual(db.execute("SELECT count(DISTINCT delivery_date) FROM orders").fetchone()[0], 75)
                self.assertTrue(db.execute("SELECT published FROM storefront").fetchone()[0])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM catalog").fetchone()[0], 184)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM storefront_requests").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT count(*) FROM staff_sessions").fetchone()[0], 0)
                if sessions:
                    self.assertIsNone(staff.session(db, sessions[0]))
                sessions.append(staff.new_session(db, demo.pos_id(db, "staff"), 3600))
                self.assertEqual(db.execute("SELECT value FROM settings WHERE key='fsn_alert_sound'").fetchone()[0],
                                 "youve-got-order")
                db.execute("UPDATE settings SET value='silent' WHERE key='fsn_alert_sound'")
                db.execute("UPDATE catalog SET price=0")
                db.execute("UPDATE storefront SET published=NULL")
                self.assertTrue(db.execute("SELECT count(*) FROM catalog WHERE price=0").fetchone()[0])
            workers.append(Mock(**{"poll.return_value": None}))
            return workers[-1]

        with TemporaryDirectory() as temp:
            original = Path(temp) / "pos.sqlite"
            original.write_text("customer")
            with patch.dict(os.environ, POS_DB=str(original), POS_CARDPOINTE_CONFIG="private"), \
                    patch.object(live_demo.subprocess, "Popen", side_effect=launch):
                live_demo.supervise([], stop, interval=0)
            self.assertEqual(original.read_text(), "customer")
        self.assertEqual(len(set(generations)), 2)
        self.assertNotEqual(*address_sets)
        self.assertTrue(all(not d.exists() for d in directories))
        for child in workers:
            child.terminate.assert_called_once()
            child.wait.assert_called_once()

    def test_wrong_mode_refuses_a_regular_published_shop_without_writing(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            path = live_demo.initialize(root / "ordinary-shop.sqlite", sample=True)
            with closing(sqlite3.connect(path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("DELETE FROM meta WHERE k='sample'")
                db.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES('access_mode','https','Access mode','text')")
                db.executemany("INSERT OR REPLACE INTO meta(k,v) VALUES (?,?)", [
                    ("operator_storefront_hosting", "1"), ("operator_storefront_design", "garden")])
                draft = storefront.normalize(db, dict(shop=dict(name="Ordinary Shop", phone="803-555-0100",
                    website_url="https://ordinary.example"), products=[dict(sku="DEMO-ROSE", availability="available")]))
                published = storefront.snapshot(db, draft, publish=True)
                db.execute("INSERT INTO storefront VALUES(1,1,?,?,datetime('now'))",
                           (storefront.serialized(draft), storefront.serialized(published)))
                storefront.set_activation(db, True)
            original = path.read_bytes()
            env = {**os.environ, **live_demo.worker_environment(root), "POS_DB": str(path)}
            mismatch = r"""
from fastapi.testclient import TestClient
from app import main
with TestClient(main.app, base_url="https://ordinary.example", follow_redirects=False) as client:
    for route in ["/", "/login", "/pos", "/checkout/payment/context", "/api/fsn/inbox"]:
        assert client.get(route).status_code == 503, route
    for route in ["/demo/start", "/checkout/", "/api/fsn/inbox/1/decision"]:
        assert client.post(route, json={}).status_code == 503, route
"""
            subprocess.run([sys.executable, "-c", mismatch], check=True, env=env, timeout=30)
            self.assertEqual(original, path.read_bytes())
            regular = r"""
from fastapi.testclient import TestClient
from app import demo_orders, main
assert not main.DEMO_MODE and not main.LIVE_DEMO
assert demo_orders.start(main) == []
client = TestClient(main.app, base_url="https://ordinary.example", follow_redirects=False)
client.cookies.set("demo_theme", "magnolia-market")
home = client.get("/?theme=petal-pop")
assert home.status_code == 200 and 'data-storefront-design="garden"' in home.text
assert "shop-demo" not in home.text and "demo_theme" not in home.headers.get("set-cookie", "")
checkout = client.get("/checkout/").text
assert "storefront-payment.js" in checkout and "live-demo" not in checkout
assert "data-email-receipt" in checkout and "data-print-receipt" in checkout
assert "demo" not in client.get("/checkout/payment/context").json()
assert client.post("/demo/start").status_code == 404
assert client.post("/demo/start?role=admin").status_code == 404
assert "demo-admin" not in client.get("/login?switch=1").text
assert "data-live-demo" not in client.get("/delivery-log").text
assert "demo-clock" not in client.get("/timeclock").text
with main.get_db() as db:
    assert not db.execute("SELECT 1 FROM staff_accounts WHERE username LIKE 'demo-%'").fetchone()
    assert not db.execute("SELECT 1 FROM delivery_log_codes").fetchone()
    assert not db.execute("SELECT 1 FROM delivery_log_delivery_locations").fetchone()
assert client.post("/checkout/", json={"demo":True}).status_code == 410
assert main.fsn_orders.connection(main)[1] is False
with main.get_rw() as db:
    db.execute("UPDATE meta SET v='virginia-heritage' WHERE k='operator_storefront_design'")
for design, _ in main.storefront.demo_themes():
    reserved = client.get("/?theme=" + design)
    assert 'data-storefront-design="virginia-heritage"' in reserved.text and "shop-demo" not in reserved.text
    assert client.get(f"/assets/theme/{design}.webp?theme={design}").status_code == 404
assert client.get("/assets/theme/bloom.webp").status_code == 200
"""
            subprocess.run([sys.executable, "-c", regular], check=True, env={**env, "POS_DEMO": "0"}, timeout=30)
            with closing(sqlite3.connect(path)) as db:
                self.assertFalse(demo.marked(db))
                self.assertFalse(db.execute("SELECT 1 FROM fsn_orders").fetchone())
                self.assertFalse(db.execute("SELECT 1 FROM storefront_requests").fetchone())
                self.assertEqual(db.execute("SELECT count(*) FROM catalog").fetchone()[0], 6)
                self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], 9)
                self.assertEqual(db.execute("SELECT value FROM settings WHERE key='shop_addr1'").fetchone()[0],
                                 "1 Example Street")
                self.assertEqual(db.execute("SELECT count(*) FROM customers WHERE zip='00000'").fetchone()[0], 4)

    def test_shopper_to_web_orders_and_pos_ticket(self):
        with TemporaryDirectory() as temp:
            live_demo.create_shop(temp)
            env = {**os.environ, **live_demo.worker_environment(Path(temp))}
            subprocess.run([sys.executable, "-c", SHOPPER], check=True, env=env, timeout=60)

    def test_live_roles_driver_reports_and_timeclock(self):
        with TemporaryDirectory() as temp:
            live_demo.create_shop(temp)
            env = {**os.environ, **live_demo.worker_environment(Path(temp))}
            subprocess.run([sys.executable, "-c", ROLES], check=True, env=env, timeout=60)


ROLES = r"""
from contextlib import closing
from io import BytesIO
from uuid import uuid4
from fastapi.testclient import TestClient
from PIL import Image
from app import demo_customers, main, staff

origin = "https://demo.example.test"
with TestClient(main.app, base_url=origin, headers={"origin": origin}, follow_redirects=False) as client:
    def start(role):
        result = client.post("/demo/start", params={"role": role})
        assert result.status_code == 303, (role, result.text[:180])
        return result.headers["location"]

    def post(url, **data):
        response = client.post(url, json=data)
        assert response.status_code == 200, (url, response.status_code, response.text[:200])
        return response.json()

    def no_pos():
        assert main.COOKIE not in client.cookies
        for path in ["/pos", "/api/staff/session", "/api/admin/staff", "/api/orders", "/api/timeclock/mine"]:
            assert client.get(path).status_code in (303, 403), path

    page = client.get("/login").text
    for text in ("Admin", "Staff", "Delivery Driver", "Timeclock Only", "demo-admin", "Garden101",
                 "demo-staff", "Petal102", "7102", "7104", "demo-clock", "Bloom106"):
        assert text in page, text
    assert "%%" not in page
    assert client.post("/demo/start?role=owner").status_code == 400
    no_pos()
    for username, password in (("demo-clock", "Bloom106"), ("demo-driver", "7104")):
        assert client.post("/login", data={"username":username,"password":password}).status_code == 401
    no_pos()
    login = client.post("/login", data={"username":"demo-admin","password":"Garden101"})
    assert login.headers["location"] == "/pos"
    admin = client.cookies[main.COOKIE]
    assert client.get("/api/staff/session").json()["admin"]
    def take_order(actor):
        choices = client.get("/api/order-taker").json()
        assert choices["selected_id"] == actor
        names = {row["id"]: row["name"] for row in choices["employees"]}
        sale = dict(order_type="Walk-In / Taken", delivery_date="2026-12-21", payment_method="cash",
                    sender_name="Example Buyer", sender_phone="8035550100", sender_address="1 Example Street",
                    items=[{"name":"Sample bouquet","price":"25","qty":1}], delivery_charge="0")
        total = post("/api/orders/quote", **sale)["grand_total"]
        for fields in ({}, {"employee_id": 103}):
            order = post("/api/orders", **sale, **fields, payment={"method":"cash","amount":str(total)})
            saved = client.get("/api/order/" + str(order["entity_id"])).json()
            assert saved["employee"] == names[fields.get("employee_id", actor)]
            assert saved["total_paid"] == total
        assert client.get("/api/order-taker").json()["selected_id"] == actor
        assert client.put("/api/order-taker", json={"employee_id":103}).status_code == 403

    take_order(101)
    assert "Switch role" in client.get("/pos").text
    assert "Delivery Driver" in client.get("/login?switch=1").text
    for path in ["/api/admin/staff", "/api/admin/registers", "/api/admin/locations", "/api/admin/delivery-log",
                 "/api/settings/payment-types", "/api/timeclock/settings", "/api/admin/storefront"]:
        result = client.get(path)
        assert result.status_code == 200, (path, result.status_code, result.text[:160])
    def check_notifications(sound, volume):
        for path in ("/api/fsn/inbox?alerts=1", "/api/web-orders?alerts=true"):
            alerts = client.get(path).json()
            assert alerts["alert_enabled"] and alerts["alert_wire_enabled"] and alerts["alert_web_enabled"]
            assert alerts["alert_sound"] == sound and alerts["alert_volume_percent"] == volume, path
            assert alerts["alerts" if "fsn" in path else "rows"], path

    check_notifications("youve-got-order", 55)
    overview = client.get("/api/payroll?due=1").json()
    assert overview["demo"] and overview["admin"]
    assert overview["captured"]["totals"]["gross"] == 34300
    assert overview["captured"]["totals"]["contractor"] == 9000
    for role in (101, 102, 104, 106):
        for operation in ("employee", "remove_employee"):
            assert client.post("/api/timeclock/" + operation, json={"worker": role}).status_code == 403
    assert client.post("/api/payroll", json={"action": "submit"}).status_code == 403
    shifts = [{"id": c["id"], "revision": c["revision"]}
              for worker in overview["captured"]["workers"] for c in worker["cards"]]
    assert len(post("/api/timeclock/approve", cards=shifts)["approved"]) == 3
    params = {"schedule": overview["schedule"]["id"], "date": overview["period"]["start_day"]}
    params["run"] = post("/api/payroll", action="prepare", **params)["run"]
    params["digest"] = client.get("/api/payroll", params=params).json()["run"]["digest"]
    post("/api/payroll", action="approve", **params)
    post("/api/payroll", action="mark_paid", confirmed=True, all=True, paid_on=overview["today"], **params)
    assert post("/api/payroll", action="close", **params)["closed"]
    setting = next(s for s in client.get("/api/settings").json() if s["key"]=="fsn_alert_sound")
    assert setting["value"] == "youve-got-order"
    assert dict(setting["options"])[setting["value"]] == "Voice · You've got a new order"
    post("/api/settings", fsn_alert_sound="garden-chimes", fsn_alert_volume=35)
    check_notifications("garden-chimes", 35)
    assert post("/api/settings", tax_rate="6.75")["ok"]
    assert any(s["key"]=="tax_rate" and s["value"]=="6.75" for s in client.get("/api/settings").json())
    for url, data in [("/api/settings", {"smtp_enabled":"1"}), ("/api/settings", {"access_mode":"lan"}),
                      ("/api/admin/staff", {"id":104,"active":False}), ("/api/settings/smtp-test", {}),
                      ("/api/admin/storefront/unpublish", {}), ("/api/admin/storefront/publish", {}),
                      ("/api/timeclock/reset_app_password", {"worker":106}), ("/checkout/payment/submit", {})]:
        assert client.post(url, json=data).status_code == 403, url
    assert client.put("/api/admin/delivery-log/codes/104", json={"code":"4567"}).status_code == 403
    login = client.post("/login?next=/pos%3Fnotification%3Dweb-orders",
                        data={"username":"demo-staff","password":"Petal102"})
    assert login.headers["location"] == "/pos?notification=web-orders"
    assert main.current_staff(admin) is None
    session = client.get("/api/staff/session").json()
    assert not session["admin"] and {"time_self", "drive", "orders", "sell"} <= set(session["permissions"]), session
    take_order(102)
    assert session["demo_generation"] and session["demo_generation"] == client.get("/api/register/context").json()["demo_generation"]
    check_notifications("garden-chimes", 35)
    assert not ({"approvals", "branch_settings", "approve_refunds", "time_approve"} & set(session["permissions"]))
    assert client.get("/api/admin/staff").status_code == 403
    assert client.post("/api/settings", json={"tax_rate":"2"}).status_code == 403
    assert client.get("/api/timeclock/mine").status_code == 200
    assert client.get("/api/payroll").status_code == 403
    assert client.post("/api/payroll", json={"action":"close", **params}).status_code == 403
    assert "Petal102" in client.get("/timeclock").text
    assert 'value="7102"' in client.get("/delivery-log").text
    assert post("/delivery-log/api/session", code="7102")["name"] == session["name"]
    for root, credentials in (("/api/timeclock/", {"self":True}),
                              ("/timeclock/api/", {"username":"demo-staff", "password":"Petal102"})):
        auth = post(root + "verify", **credentials)
        prior = post(root + "week", nonce=auth["nonce"], week=auth["week"]["previous"])
        assert prior["week"]["next"] == auth["week"]["start_day"]
    staff_token = client.cookies[main.COOKIE]
    assert start("driver") == "/delivery-log"
    no_pos()
    assert main.current_staff(staff_token) is None
    driver = client.get("/delivery-log")
    assert 'value="7104"' in driver.text and 'data-live-demo' in driver.text
    assert "Do not visit these addresses" in driver.text
    assert "geolocation=()" in driver.headers["permissions-policy"]
    assert client.get("/delivery-log/api/stops").status_code == 401
    assert client.post("/delivery-log/api/session", json={"code":"9999"}).status_code == 401
    assert post("/delivery-log/api/session", code="7104")["name"] == "Jamie Sample"
    no_pos()
    stops = client.get("/delivery-log/api/stops").json()
    done = [s for s in stops["rows"] if s["outcome"]=="delivered"]
    assert done and all(s["has_photo"] and s["has_signature"] for s in done)
    assert not any(s["can_add_proof"] for s in stops["rows"])
    pending = next(s for s in stops["rows"] if s["outcome"]!="delivered")
    assert client.post("/delivery-log/api/location", json={}).status_code == 403
    eid = pending["entity_id"]
    assert post(f"/delivery-log/api/stops/{eid}/delivered", date=stops["date"], route=pending.get("route"),
                photo="discard", signature="discard")["ok"]
    for kind, fmt in (("photo","JPEG"), ("signature","PNG")):
        r = client.get(f"/delivery-log/api/proof/order/{eid}/{kind}")
        assert r.status_code == 200, r.status_code
        with Image.open(BytesIO(r.content)) as image:
            assert image.format == fmt and image.width > 200
            image.verify()
    assert start("clock") == "/timeclock"
    no_pos()
    assert client.get("/delivery-log/api/stops").status_code == 401
    clock = client.get("/timeclock").text
    assert 'value="demo-clock"' in clock and 'value="Bloom106"' in clock
    assert client.post("/timeclock/api/verify", json={"username":"demo-driver","password":"7104"}).status_code == 401
    auth = post("/timeclock/api/verify", username="demo-clock", password="Bloom106")
    assert "in" in auth["actions"] and auth["sample"] and not auth["lookup"]
    punch = post("/timeclock/api/punch", location=auth["locations"][0]["id"], action="in", nonce=auth["nonce"],
                 request_key=uuid4().hex, job=auth["jobs"][0], gps={"latitude": 0, "longitude": 0})
    assert punch["action"] == "in", punch
    assert punch["address"] == "1692 Carolina Ave, Orangeburg, SC 29115"
    no_pos()
    assert client.post("/demo/start?role=admin").status_code == 400
    assert client.post("/login", data={"username":"demo-admin","password":"Garden101"}).status_code == 303
    history = client.get("/api/delivery-history?calendar=true").json()
    assert len(history["rows"]) >= 4 and history["days"][history["today"]] >= 4
    assert all(row["has_photo"] and row["has_signature"] for row in history["rows"])
    for record in [eid, done[0]["entity_id"], 7, 9]:
        report = client.get(f"/api/delivery-history/report/order/{record}")
        assert report.status_code == 200, (record, report.text[:200])
        assert all(t in report.text for t in ["data:image/jpeg;base64,", "data:image/png;base64,",
                                             "Open map at", "Demo only", "/pos#delivery-history"])
        with closing(main.get_db()) as db:
            address = db.execute("SELECT shipping_addr_raw FROM orders WHERE entity_id=?", (record,)).fetchone()[0]
            site = demo_customers.destinations()[address]
            assert site.street in report.text and f"Open map at {site.latitude:.6f}, {site.longitude:.6f}" in report.text
    with closing(main.get_db()) as db:
        site = demo_customers.destinations()[pending["address"]]
        saved = db.execute('''SELECT latitude,longitude,actual_miles FROM delivery_log_delivery_locations
                              JOIN delivery_assignments USING(entity_id,driver_id) WHERE entity_id=?''', (eid,)).fetchone()
        assert tuple(saved) == (site.latitude, site.longitude, site.outbound)
        assert staff.authenticate(db, "demo-admin", "Garden101")["id"] == 101
        assert staff.authenticate(db, "demo-staff", "Petal102")["id"] == 102
        assert not staff.authenticate(db, "demo-clock", "Bloom106")
        assert not staff.authenticate(db, "demo-driver", "7104")
        completed = db.execute("SELECT count(*) FROM orders WHERE order_type LIKE '% / Delivery' AND detail_status='Taken/Delivered'").fetchone()[0]
        assert completed > 450
        assert completed == db.execute('''SELECT count(*) FROM delivery_log_proof p
            JOIN delivery_log_delivery_locations l USING(entity_id,driver_id) JOIN orders o USING(entity_id)
            WHERE length(p.photo)>1000 AND length(p.signature)>300 AND l.accuracy>0
            AND o.order_type LIKE '% / Delivery' AND o.detail_status='Taken/Delivered' ''').fetchone()[0]
        assert not db.execute("SELECT 1 FROM delivery_log_locations").fetchone()
        assert not db.execute("SELECT 1 FROM gateway_payment_attempts").fetchone()
"""


SHOPPER = r"""
from contextlib import closing
from html import escape
import sqlite3
from uuid import uuid4
from fastapi.testclient import TestClient
from app import demo_customers, main

origin = "https://demo.example.test"
with TestClient(main.app, base_url=origin, headers={"origin": origin}, follow_redirects=False) as client:
    themes = main.storefront.demo_themes()
    home = client.get("/")
    assert home.status_code == 200 and 'href="/pos"' in home.text
    assert 'aria-label="Previous theme"' in home.text and 'aria-label="Next theme"' in home.text
    assert "noindex" in home.headers["x-robots-tag"]
    assert "Disallow: /" in client.get("/robots.txt").text
    first = themes[0][0]
    assert f'data-storefront-design="{first}"' in home.text
    with closing(sqlite3.connect(main.DB)) as db, db:
        db.execute("UPDATE meta SET v='virginia-heritage' WHERE k='operator_storefront_design'")
    client.cookies.clear()
    client.cookies.set("demo_theme", "virginia-heritage", domain="demo.example.test", path="/")
    for route in ["/", "/?theme=virginia-heritage", "/products/roses/?theme=sunlit-florist",
                  "/checkout/?theme=virginia-heritage", "/?theme=unknown-customer"]:
        blocked = client.get(route)
        assert f'data-storefront-design="{first}"' in blocked.text
        assert "Virginia Heritage" not in blocked.text
    assert client.get("/assets/theme/bloom.webp?theme=virginia-heritage").status_code == 404
    assert client.get("/assets/theme.css?theme=virginia-heritage").text == client.get("/assets/theme.css?theme="+first).text
    styles = set()
    for index, (key, label) in enumerate(themes):
        page = client.get("/?theme=" + key)
        assert f'data-storefront-design="{key}"' in page.text and "no-store" in page.headers["cache-control"]
        assert f'assets/theme/{key}.webp?theme={key}' in page.text and escape(label) in page.text
        assert f'?theme={themes[index - 1][0]}" aria-label="Previous theme"' in page.text
        assert f'?theme={themes[(index + 1) % len(themes)][0]}" aria-label="Next theme"' in page.text
        assert client.get(f"/assets/theme/{key}.webp?theme={key}").content[:4] == b"RIFF"
        styles.add(client.get("/assets/theme.css").text)
        results = client.get("/catalog/?q=roses&min=30")
        assert f'data-storefront-design="{key}"' in results.text and "q=roses&amp;min=30&amp;theme=" in results.text
        assert "live-demo-checkout.js" in client.get("/checkout/").text
    assert len(styles) == len(themes)
    assert client.get("/static/fonts/great-vibes.woff2").content[:4] == b"wOF2"
    client.get("/?theme=" + first)
    item = client.get("/products/roses/")
    assert f'data-storefront-design="{first}"' in item.text and item.text.count("data-storefront-addon") == 4
    assert all(f'data-variant="{v}"' in item.text for v in ("Standard", "Deluxe", "Premium"))
    client.cookies.clear()
    assert f'data-storefront-design="{first}"' in client.get("/").text
    checkout = client.get("/checkout/").text
    assert "live-demo-checkout.js" in checkout and "tokenizer" not in checkout and "storefront-payment.js" not in checkout
    assert "data-email-receipt" not in checkout and "data-print-receipt" in checkout
    assert client.get("/static/live-demo-checkout.js").status_code == 200
    assert client.get("/pos").headers["location"].startswith("/login")
    context = client.get("/checkout/payment/context").json()
    assert context["demo"] and context["enabled"]
    sample, cid = context["sample"], context["recipient_id"]
    assert client.get(f"/checkout/payment/context?demo_recipient={cid}").json()["sample"] == sample
    with closing(sqlite3.connect(main.DB)) as db:
        baseline = db.execute("SELECT count(*) FROM orders").fetchone()[0]
        contacts = dict(db.execute("SELECT name,billing_raw FROM customers"))
        assert sample["address"] == contacts[sample["recipient"]]
        assert sample["billing_address"] == contacts[sample["name"]]
        assert sample["address"] == f'{sample["recipient_street"]}\n{sample["recipient_city"]}, SC {sample["recipient_postal"]}'
        assert sample["billing_address"] != sample["address"]
    key = uuid4().hex
    order = dict(request_key=key, generation=context["generation"], date=context["today"], time="14:30",
                 fulfillment="delivery", address=sample["address"], recipient_id=cid, location_id="1",
                 email="discard@example.invalid", name="Discard This", instructions="Discard this too",
                 message="Happy birthday!", occasion="Birthday",
                 items=[dict(product="roses", size=2, variant="Premium", unit_cents=8900, quantity=1),
                        dict(product="box-of-chocolates", size=-1, variant="", unit_cents=1600, quantity=1),
                        dict(product="celebration-balloons", size=1, variant="Deluxe", unit_cents=1800, quantity=1),
                        dict(product="stuffed-teddy-bear", size=0, variant="Standard", unit_cents=1800, quantity=1)])
    estimate = client.post("/checkout/estimate", json=order).json()
    assert estimate["subtotal_cents"] == 14100 and estimate["delivery_cents"] == 800, estimate
    order.update(amount_cents=estimate["amount_cents"], address="Discard this street", billing_address="Discard this too")
    assert client.post("/checkout/", json=dict(order, recipient_id=-1)).status_code == 400
    assert client.post("/checkout/", json=order, headers={"origin":"https://other.example"}).status_code == 403
    assert client.post("/checkout/", json=dict(order, generation="stale")).status_code == 409
    assert client.post("/checkout/", json=dict(order, amount_cents=1)).status_code == 400
    response = client.post("/checkout/", json=order)
    assert response.status_code == 200, response.text
    ack = response.json()
    assert ack["receipt"]["amount_cents"] == estimate["amount_cents"] and ack["receipt"]["name"] == "Sample Customer"
    assert ack["receipt"]["address"] == sample["address"]
    assert ack["receipt"]["shop_address"] == "1692 Carolina Ave, Orangeburg, SC 29115"
    assert client.post("/checkout/", json=order).json()["reference"] == ack["reference"]
    login = client.post("/demo/start", params={"next":"/pos?notification=web-orders"})
    assert login.headers["location"] == "/pos?notification=web-orders"
    assert "View storefront" in client.get("/pos").text
    assert not client.get("/api/staff/session").json()["admin"]
    categories = client.get("/api/categories").json()
    assert categories["total"] == 15 and min(c["products"] for c in categories["rows"]) >= 12
    rows = client.get("/api/web-orders").json()["rows"]
    assert len(rows) == 2 and all(r["status"] == "pending" for r in rows)
    details = next(r["details"] for r in rows if r["key"] == key)
    assert details["demo"] and details["totals"] == estimate and "discard" not in str(details).lower(), details
    assert sum(i["is_addon"] for i in details["items"]) == 3
    assert client.get(details["items"][0]["photo_url"]).headers["content-type"] == "image/webp"
    review = "/api/web-orders/request/" + key
    accepted = client.post(review, json={"action":"accept"})
    assert accepted.status_code == 200 and accepted.json()["order_id"] == baseline + 1, accepted.text
    eid = accepted.json()["order_id"]
    client.post(review, json={"action":"accept"})
    pickup = dict(order, request_key=uuid4().hex, fulfillment="pickup")
    pickup["amount_cents"] = client.post("/checkout/estimate", json=pickup).json()["amount_cents"]
    assert client.post("/checkout/", json=pickup).status_code == 200
    declined = client.post("/api/web-orders/request/" + pickup["request_key"], json={"action":"reject","reason":"Practice"})
    assert declined.status_code == 200 and declined.json()["ok"]
    for url in ("/checkout/payment/quote", "/checkout/payment/submit", "/api/settings/smtp-test",
                "/api/web-orders/card/" + key, "/website-visitor/code", f"/api/order/{eid}/refund", "/api/terminal-print/jobs"):
        assert client.post(url, json={}).status_code == 403, url
    with closing(sqlite3.connect(main.DB)) as db:
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == baseline + 1
        assert db.execute("SELECT count(*) FROM order_items WHERE entity_id=?", (eid,)).fetchone()[0] == 4
        assert db.execute("SELECT round(grand_total*100) FROM orders WHERE entity_id=?", (eid,)).fetchone()[0] == estimate["amount_cents"]
        assert not db.execute("SELECT 1 FROM payments WHERE entity_id=?", (eid,)).fetchone()
        assert not db.execute("SELECT 1 FROM gateway_payment_attempts").fetchone()
        assert not db.execute("SELECT 1 FROM inventory_reservations WHERE request_key=? AND state='reserved'", ("web:" + key,)).fetchone()
    # Exercise every remaining scheduled arrival without waiting an hour.
    from app import demo_orders, fsn_reference
    def no_network(*args):
        raise AssertionError("Demo inbox must never use FSN credentials or remote photos")
    main.fsn_orders.fsn.token_for_environment = fsn_reference.download_image = no_network
    jobs = demo_orders.prepare(main)
    for delay, args in jobs:
        if delay:
            demo_orders.arrive(main, *args)
    wires = client.get("/api/fsn/inbox").json()
    web = client.get("/api/web-orders").json()["rows"]
    assert wires["enabled"] and wires["demo"] and 2 <= len(wires["alerts"]) <= 5, wires
    assert 2 <= len([r for r in web if r["status"] == "pending"]) <= 5
    assert len(wires["rows"]) + len([r for r in web if r["status"] == "pending"]) == len(jobs)
    for row in web:
        if row["status"] == "pending":
            info = row["details"]
            if info["fulfillment"] == "delivery":
                assert info["address"] == contacts[info["recipient"]]
            else:
                assert not info["address"]
            assert all(line["photo_url"] and line["recipe"] for line in row["details"]["items"])
    for row in wires["rows"]:
        for person in (row["details"]["sender"], row["details"]["recipient"]):
            assert main.fsn_orders.full_address(person) == contacts[person["name"]]
        assert not row["accept_blocked"] and all(i["product"]["recipe"] for i in row["details"]["items"])
    assert client.post("/api/fsn/acknowledge", json=dict(environment="development", alerts=wires["alerts"])).status_code == 200
    for row, action in zip(wires["rows"], ["accept", "reject"]):
        number = row["order_id"]
        image = client.get(f"/api/fsn/orders/{number}/reference-image/0?environment=development")
        assert image.status_code == 200 and image.headers["content-type"] == "image/webp"
        payload = dict(action=action, reason="Practice", revision=row["revision"], environment="development")
        url = f"/api/fsn/inbox/{number}/decision"
        assert client.post(url, json=dict(payload, environment="production")).status_code == 409
        result = client.post(url, json=payload)
        assert result.status_code == 200, result.text
        assert client.post(url, json=payload).status_code == 409
        reviewed = client.get("/api/fsn/inbox?review_order=" + number).json()["review_order"]
        assert reviewed["state"] == ("accepted" if action == "accept" else "rejected")
        if action == "accept":
            eid = reviewed["entity_id"]
            assert client.get(f"/api/order/{eid}/fsn-reference/image/1").content == image.content
            assert client.get(f"/api/order/{eid}").json()["items"][0]["recipe"] == row["details"]["items"][0]["product"]["recipe"]
    scheduled = next(r for r in web if r["status"] == "pending" and r["details"]["fulfillment"] == "delivery")
    result = client.post("/api/web-orders/request/" + scheduled["key"], json={"action":"accept"})
    assert result.status_code == 200 and result.json()["status"] == "accepted", result.text
    with closing(sqlite3.connect(main.DB)) as db:
        assert db.execute("SELECT count(*) FROM orders").fetchone()[0] == baseline + 3
        for account, buyer, billing, name, address, miles in db.execute(
                '''SELECT customer_id,customer_name,billing_addr_raw,shipping_name,shipping_addr_raw,
                          estimated_round_trip_miles FROM orders WHERE entity_id>?''', (baseline,)):
            assert account and billing == contacts[buyer] and address == contacts[name], (account,buyer,billing,name,address)
            assert miles == demo_customers.destinations()[address].round_trip
        assert not db.execute("SELECT 1 FROM gateway_payment_attempts").fetchone()
"""
