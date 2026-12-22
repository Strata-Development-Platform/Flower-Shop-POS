"""Signed-in API regression coverage for branch and staff boundaries."""
from datetime import date, timedelta
import gzip
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from html import unescape
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from fastapi.testclient import TestClient


class LocationTest(unittest.TestCase):
    def test_shop_write_off_is_authorized_audited_and_not_money_received(self):
        self.post(self.owner, "/api/staff/register", {"register_id": 1})
        baseline = self.get(self.owner, "/api/reports/pos-summary")["metrics"]
        sales, _, _ = self.add_staff("writeoff-sales", [(1, "sales")])
        body = {"items": [{"name": "Shop gift", "price": "30", "qty": 1}],
                "order_type": "Phone / Delivery", "delivery_charge": "0", "payment_method": "write_off",
                "write_off_category": "complimentary", "write_off_reason": "Shop-funded sympathy arrangement"}
        self.post(sales, "/api/orders", body, 403)
        self.post(self.owner, "/api/orders", {**body, "write_off_reason": ""}, 400)
        self.post(self.owner, "/api/orders", {**body, "write_off_category": "invalid"}, 400)
        self.post(self.owner, "/api/orders", {**body, "payment": {"method":"write_off","amount":"30"}}, 400)
        self.post(self.owner, "/api/orders", {**body, "charge_to_house_account":True}, 400)
        self.post(self.owner, "/api/orders", {**body, "print_receipt":True}, 400)
        saved = self.post(self.owner, "/api/orders", {**body, "request_key":"writeoff-order-test"})
        eid = saved["entity_id"]
        order = self.get(self.owner, f"/api/order/{eid}")
        self.assertEqual(order["payment_method"], "write_off")
        self.assertEqual(order["financial"]["kind"], "Shop write-off")
        self.assertEqual(order["financial"]["paid"], 0)
        self.assertEqual(order["financial"]["due"], 0)
        self.assertFalse(order["financial"]["house"])
        self.assertEqual(self.post(self.owner, "/api/orders", {**body, "request_key":"writeoff-order-test"})["entity_id"], eid)
        self.post(self.owner, f"/api/order/{eid}/email-receipt", {}, 409)
        self.get(self.owner, f"/print/{eid}/invoice", 409)
        self.assertEqual(self.get(self.owner, "/api/reports/pos-summary")["metrics"], baseline)
        report = self.get(self.owner, "/api/reports/shop-write-offs")
        self.assertEqual(report["metrics"][0]["value"], 30)
        self.assertEqual(report["rows"][0]["entity_id"], eid)
        self.assertIn("Shop-funded", report["rows"][0]["write_off_reason"])
        self.assertEqual(self.get(self.owner, "/api/reports/shop-write-offs?category=promotion")["rows"], [])
        csv_report = self.owner.get("/api/reports/shop-write-offs?category=complimentary&export=csv")
        self.assertEqual(csv_report.status_code, 200)
        self.assertIn("text/csv", csv_report.headers["content-type"])
        self.assertIn("Shop-funded sympathy arrangement", csv_report.text)
        self.assertIn("Retail value before tax", csv_report.text)
        preview = self.get(self.owner, f"/api/order/{eid}/payment-type")
        self.assertTrue(preview["blocked"])
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (eid,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM audit_log WHERE tbl='orders' AND row_id=? AND field='shop_write_off'", (eid,)).fetchone()[0], 1)
        self.post(self.owner, f"/api/order/{eid}/status", {"status":"Cancelled"})
        report = self.get(self.owner, "/api/reports/shop-write-offs")
        self.assertEqual(report["metrics"][0]["value"], 0)
        self.assertEqual(report["rows"][0]["write_off_status"], "Cancelled")

    def test_cod_order_partial_receipts_and_outstanding_balance(self):
        self.post(self.owner, "/api/staff/register", {"register_id": 1})
        body = {"items": [{"name": "Roses", "price": "30", "qty": 1}],
                "delivery_charge": "0", "payment_method": "cod", "order_type": "Phone / Delivery"}
        eid = self.post(self.owner, "/api/orders", body)["entity_id"]
        url = f"/api/order/{eid}/payment-type"
        view = self.get(self.owner, url)
        self.assertTrue(view["cod"])
        due = view["due_cents"]
        self.assertGreater(due, 1000)
        outstanding = self.get(self.owner, "/api/cod-orders")
        self.assertEqual(outstanding["total_cents"], due)
        payload = {"digest": view["digest"], "method": "cash", "reason": "COD deposit",
                   "mark_paid": True, "received_cents": 1000}
        result = self.post(self.owner, url, payload)
        self.assertFalse(result["marked_paid"])
        self.assertEqual(result["remaining_cents"], due - 1000)
        self.post(self.owner, url, payload, status=409)
        view = self.get(self.owner, url)
        payload.update(digest=view["digest"], received_cents=due, method="check", check_number="123")
        self.post(self.owner, url, payload, status=400)
        payload["received_cents"] = due - 1000
        self.assertTrue(self.post(self.owner, url, payload)["marked_paid"])
        self.assertEqual(self.get(self.owner, "/api/cod-orders")["rows"], [])
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT payment_method FROM orders WHERE entity_id=?", (eid,)).fetchone()[0], "cod")
            self.assertEqual([row[0] for row in db.execute("SELECT method FROM payments WHERE entity_id=? ORDER BY id", (eid,))], ["cash", "check"])
            ledger = self.main.financials.OrderLedger(db, entity_id=eid).entries[eid]
            self.assertFalse(ledger["house"])
            self.assertEqual(ledger["due"], 0)

    def test_standing_restart_preserves_history_and_reprices_future_drafts(self):
        from app import standing
        url = "/api/standing-orders"
        owner = self.owner
        manager, _, _ = self.add_staff("scheduler", [(1,"manager")])
        with patch.object(standing, "today", return_value=date(2027,1,12)):
            sid = self.post(owner,url,dict(customer_name="Sender",recipient_name="Recipient",
                shipping_address="12 Main St",items=[dict(name="Roses",price="15")],
                frequency="weekly",next_date="2027-01-12",end_date="2027-01-12"))["id"]
            target = f"{url}/{sid}"
            self.post(owner,target+"/generate",dict(next_date="2027-01-12"))
            old = self.get(owner,url)["rows"][0]
            self.assertEqual(old["display_status"],"ended")
            link = dict(kind="schedule",id=sid,revision=old["revision"])
            change = dict(restart=link,next_date="2027-01-13",delivery_charge="6",
                          items=[dict(name="Roses",qty=2,price="22.50")])
            self.post(manager,url,change,403)
            self.post(manager,target,dict(status="active",end_date=None),403)
            self.post(owner,url,dict(change,restart=dict(link,revision="stale")),409)
            for invalid in ("2027-01-11","2027-01-12"):
                self.post(owner,url,dict(change,next_date=invalid),400)
            new = self.post(owner,url,change)["id"]
            new_target = f"{url}/{new}"
            self.post(owner,new_target,dict(notes="Updated"))
            self.post(owner,url,change,409)
            rows = {r["id"]:r for r in self.get(owner,url)["rows"]}
            self.assertEqual(rows[sid],dict(old,restarted_as=new))
            self.assertEqual(rows[new]["activity"],{})
            self.assertEqual(rows[new]["display_status"],"active")
            self.assertIsNone(rows[new]["end_date"])
            self.assertEqual(rows[new]["frequency"],"weekly")
            result = self.post(owner,new_target+"/generate",dict(next_date=change["next_date"]))
            ticket = self.get(owner,"/api/order/"+str(result["order"]["entity_id"]))
            self.assertEqual(float(ticket["items"][0]["price"]),22.5)
            self.assertEqual(float(ticket["items"][0]["qty"]),2)
            self.assertEqual(float(ticket["delivery_charge"]),6)
            self.assertEqual(ticket["payments"],[])
            self.assertEqual(result["next_date"],"2027-01-20")

    def test_standing_restart_historical_reference_requires_store_and_rule(self):
        from app import standing
        url = "/api/standing-orders"
        owner = self.owner
        with patch.object(standing,"today",return_value=date(2027,1,12)):
            body = dict(restart=dict(kind="ticket",id=1),customer_name="Sender",description="Vase",
                        price=35,next_date="2027-01-12",frequency="monthly")
            self.post(owner,url,body,404)
            self.post(owner,"/api/order/1/note",dict(text="Standing order ended 2026-01-01. Monthly vase"))
            before = self.get(owner,url)["references"][0]
            self.post(owner,url,dict(body,frequency=None),400)
            new = self.post(owner,url,body)["id"]
            self.post(owner,url,body,409)
            board = self.get(owner,url)
            self.assertEqual(board["references"],[dict(before,restarted_as=new)])
            self.assertEqual(board["rows"][0]["original"],before["increment_id"])
            self.assertEqual(board["alerts"][0]["phase"],"today")
            self.post(owner,"/api/staff/location",{"location_id":self.branch})
            self.post(owner,url,body,404)

    def test_standing_two_terminals_process_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from app import standing
        manager, _, _ = self.add_staff("second-terminal", [(1, "manager")])
        url = "/api/standing-orders"
        with patch.object(standing, "today", return_value=date(2027, 1, 12)):
            sid = self.post(self.owner, url, dict(customer_name="Sender", description="Roses",
                            price=35, next_date="2027-01-12", frequency="weekday"))["id"]
            target = f"{url}/{sid}"
            old = self.get(self.owner, url)["rows"][0]
            self.post(manager, target, dict(notes="Use pink roses"))
            self.post(self.owner, target+"/generate", dict(next_date=old["next_date"], revision=old["revision"]), 409)
            barrier = Barrier(2)
            def process(client):
                barrier.wait(timeout=10)
                return client.post(target+"/generate", json={"next_date": old["next_date"]}).status_code
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(process, [self.owner, manager])), [200, 409])
            saved = self.get(manager, url)["rows"][0]
            self.assertEqual(saved["next_date"], "2027-02-09")
            self.assertEqual(len(saved["activity"]), 1)
            with self.main.get_db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM orders WHERE is_draft=1").fetchone()[0], 1)

    def test_standing_calendar_rules(self):
        from app import standing as so
        advance = so.advance
        self.assertEqual(advance(date(2027,1,12), "weekday", 12), date(2027,2,9))
        self.assertEqual(advance(date(2027,1,29), "last", 29), date(2027,2,26))
        self.assertEqual(advance(date(2028,2,29), "yearly", 29), date(2029,2,28))
        self.assertEqual(advance(date(2027,2,28), "monthly", 31), date(2027,3,31))
        self.assertEqual(advance(date(2027,1,11), "weekly", 11, 2, [0,4]), date(2027,1,15))
        self.assertEqual(advance(date(2027,1,15), "weekly", 11, 2, [0,4]), date(2027,1,25))
        with self.assertRaises(ValueError):
            so.clean(dict(customer_name="Test",description="Flowers",frequency="weekday",next_date="2027-01-29"))
        old = dict(frequency="monthly", description="Second Tuesday of each month.", next_date="2027-01-12")
        self.assertEqual(so.unpack(old)["frequency"], "weekday")
        self.assertEqual(so.unpack(dict(old,next_date="2027-01-13"))["frequency"], "monthly")

    def test_standing_reminders_and_final_draft(self):
        from app import standing
        url = "/api/standing-orders"
        owner = self.owner
        manager, _, _ = self.add_staff("clockless", [(1,"manager")])
        payload = dict(customer_name="Sender", recipient_name="Recipient", shipping_address="12 Main St",
                       recipient_phone="8045550145",card_message="Thank you",delivery_instructions="Side door",
                       items=[dict(name="Roses",qty=2,price="15"),dict(name="Vase",price="5")],
                       frequency="weekday",next_date="2027-01-12",end_date="2027-01-12",delivery_charge="4")
        sid = self.post(owner,url,payload)["id"]
        target = f"{url}/{sid}"
        alerts = lambda client:self.get(client,url+"/due")["alerts"]
        ack = dict(action="acknowledge",date="2027-01-12",phase="tomorrow")
        with patch.object(standing,"today",return_value=date(2027,1,10)) as clock:
            self.assertEqual(alerts(owner),[])
            clock.return_value += timedelta(days=1)
            self.assertEqual(alerts(owner)[0]["phase"],"tomorrow")
            self.post(manager,target,ack)
            self.assertEqual(alerts(owner),[])
            self.assertEqual(self.get(owner,url)["rows"][0]["next_date"],ack["date"])
            process = dict(next_date=ack["date"])
            process["details"] = dict(card_message="This ticket only",payment={"amount":99},
                                      charge_to_house_account=True,next_date="2030-01-01")
            result = self.post(owner,target+"/generate",process)
            self.post(manager,target+"/generate",process,409)
            self.assertEqual(result["next_date"],"2027-02-09")
            eid = result["order"]["entity_id"]
            ticket = self.get(owner,f"/api/order/{eid}")
            self.assertEqual(ticket["is_draft"],1)
            self.assertEqual(ticket["shipping_name"],"Recipient")
            self.assertEqual(ticket["card_message"],"This ticket only")
            self.assertEqual(self.get(owner,url)["rows"][0]["card_message"],"Thank you")
            self.assertEqual(ticket["delivery_instructions"],"Side door")
            self.assertEqual(len(ticket["items"]),2)
            self.assertEqual(ticket["payments"],[])
            self.assertEqual(alerts(manager),[])
            clock.return_value += timedelta(days=1)
            self.assertEqual(alerts(manager)[0]["order"],eid)
            self.assertEqual(alerts(owner)[0]["phase"],"today")
            self.post(owner,target,ack,409)
            self.post(owner,target,dict(ack,phase="today"))
            self.assertEqual(alerts(manager),[])
            self.assertEqual(self.get(owner,url)["rows"][0]["display_status"],"ended")
            self.post(owner,target+"/generate",dict(next_date=result["next_date"]),409)
            clock.return_value += timedelta(days=1)
            self.assertEqual(self.get(owner,url)["upcoming"],[])

    def test_standing_retention_skip_pickup_and_location_scope(self):
        from app import standing
        url = "/api/standing-orders"
        owner = self.owner
        self.post(owner,"/api/order/1/note",dict(text="Standing order ended 2026-01-01. Historical bouquet"))
        self.post(owner,"/api/order/1/note",dict(text="Private ordinary note"))
        with patch.object(standing,"today",return_value=date(2027,1,1)):
            sid = self.post(owner,url,dict(customer_name="Sender",description="Vase",price=15,
                frequency="weekly",next_date="2027-01-01",fulfillment="pickup",pickup_time="11:30"))["id"]
            target = f"{url}/{sid}"
            self.assertEqual(len(self.get(owner,url)["references"]),1)
            self.post(owner,target+"/generate",dict(next_date="2027-01-01",skip=True))
            self.assertFalse(self.get(owner,url)["alerts"])
            result=self.post(owner,target+"/generate",dict(next_date="2027-01-08"))
            ticket=self.get(owner,"/api/order/"+str(result["order"]["entity_id"]))
            self.assertEqual(ticket["pickup_time"],"11:30")
            self.post(owner,target,dict(status="ended"))
            self.assertEqual(self.get(owner,url)["rows"][0]["display_status"],"ended")
            self.assertFalse(self.get(owner,url)["upcoming"])
            self.post(owner,"/api/staff/location",{"location_id":self.branch})
            self.assertEqual(self.get(owner,url)["references"],[])
            self.assertEqual(self.get(owner,url)["rows"],[])
            self.post(owner,target,dict(status="active"),403)

    def test_payment_provider_settings_view_is_validated_and_persisted(self):
        rows=self.get(self.owner, '/api/settings')
        self.assertEqual(next(row['value'] for row in rows if row['key']=='payment_settings_provider'), 'cardpointe')
        self.post(self.owner, '/api/settings', {'payment_settings_provider':'stripe'})
        rows=self.get(self.owner, '/api/settings')
        self.assertEqual(next(row['value'] for row in rows if row['key']=='payment_settings_provider'), 'stripe')
        self.post(self.owner, '/api/settings', {'payment_settings_provider':'unexpected'}, 400)
        rows=self.get(self.owner, '/api/settings')
        self.assertEqual(next(row['value'] for row in rows if row['key']=='payment_settings_provider'), 'stripe')

    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        db = Path(temp) / "pos.sqlite"
        self.enterContext(patch.dict(os.environ, {"POS_SECRET": str(Path(temp) / "secret")}))
        from app import main, staff
        self.main = main
        self.staff = staff
        self.enterContext(patch.object(main, "DB", str(db)))
        self.enterContext(patch.object(main, "INITIAL_PASSWORD_FILE", Path(temp) / "initial-admin-password"))
        self.enterContext(patch.object(main, "GOOGLE_KEYS_DIR", Path(temp) / "google-keys"))
        self.enterContext(patch.object(main, "ARGON_HASH", staff.PASSWORDS.hash("server setup password")))
        with sqlite3.connect(db) as con:
            con.executescript(Path("src/schema.sql").read_text())
            con.executescript(Path("src/schema_writes.sql").read_text())
            con.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES('access_mode','https','Access','text')")
            con.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES('shop_addr1','10 Shop Lane','Street','text')")
            con.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES('shop_addr2','Example, SC 29115','City','text')")
            con.execute("INSERT INTO orders(entity_id,increment_id,store_name,grand_total,base_grand_total) VALUES(1,'500','Legacy',20,20)")
            con.execute("INSERT INTO payments(entity_id,method,amount) VALUES(1,'cash',20)")
        self.owner = self.client()
        self.assertEqual(self.owner.get("/").status_code, 303)
        self.sign_in_temporary(self.owner, "admin", "server setup password")
        self.change_temporary_password(self.owner, "server setup password", "owner password long")
        self.branch = self.post(self.owner, "/api/admin/locations", {"code":"WEST","name":"West Shop"})["id"]

    def client(self):
        return TestClient(self.main.app, base_url="https://pos.example.test", follow_redirects=False)

    def sign_in_temporary(self, client, username, password):
        response = client.post("/login", data={"username": username, "password": password})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/password/change")
        self.assertIn("Max-Age=900", response.headers["set-cookie"])

    def change_temporary_password(self, client, current, new):
        response = client.post("/password/change", data={"current_password": current,
            "password": new, "confirmation": new})
        self.assertEqual(response.status_code, 303, response.text)
        self.assertEqual(response.headers["location"], "/")

    def post(self, client, path, body, status=200):
        if path == "/api/orders":
            # Valid checkout fixtures have contact information. Missing-contact
            # tests use the raw client so omissions cannot be filled here.
            from app import order_intake
            body = dict(body)
            body.setdefault("delivery_date", "2026-11-20")
            with self.main.get_db() as db:
                buyer = db.execute("SELECT * FROM customers WHERE customer_id=?", (body.get("customer_id"),)).fetchone()
            buyer = dict(buyer) if buyer else (body.get("new_customer") or {})
            for role in ("sender", "recipient"):
                parts = order_intake.contact_parts(body, role, buyer, self.main.customer_address(buyer))
                body.setdefault(role + "_name", parts["name"] or ("Fixture Sender" if role == "sender" else "Fixture Recipient"))
                body.setdefault("sender_address" if role == "sender" else "shipping_address", parts["address"] or "25 Fixture Road")
                body.setdefault(role + "_phone", parts["phone"] or "8035550199")
        r = client.post(path, json=body)
        self.assertEqual(r.status_code, status, (path,r.text))
        return r.json()

    def get(self, client, path, status=200):
        r = client.get(path)
        self.assertEqual(r.status_code, status, (path,r.text))
        return r.json()

    def share_driver_location(self, phone):
        endpoint = "/delivery-log/api/location"
        key = self.post(phone, endpoint, {"action": "start"})["share_key"]
        self.post(phone, endpoint, {"action": "update", "share_key": key,
                                   "latitude": 33.49, "longitude": -80.86, "accuracy": 25})
        return key

    def add_staff(self, username, grants, company=None):
        profile = {"username":username,"name":username,"password":"staff password long",
                   "grants":[{"location_id":branch,"grant_name":role} for branch,role in grants],"company_role":company}
        uid = self.post(self.owner, "/api/admin/staff", dict(profile, must_change_password=True))["id"]
        client = self.client()
        self.sign_in_temporary(client, username, "staff password long")
        self.change_temporary_password(client, "staff password long", "staff permanent password")
        return client, uid, profile


    def test_terminal_printer_profiles_are_admin_only_and_mode_toggle_preserves_assignments(self):
        endpoint = "/api/settings/terminal-printers"
        worker, _, _ = self.add_staff("printer-cashier", [(1, "sales")])
        self.get(worker, endpoint, 403)
        self.post(worker, endpoint, {"name": "Front"}, 403)
        first = self.post(self.owner, endpoint, {"name": "Front counter"})
        second = self.post(self.owner, endpoint, {"name": "Back counter"})
        path = endpoint + "/" + first["terminal_id"]
        self.assertEqual(worker.put(path, json={"mode": "configured"}).status_code, 403)
        response = self.owner.put(path, json={"mode": "configured", "printers": {"ticket": "Office"}})
        self.assertEqual(response.status_code, 200, response.text)
        response = self.owner.put(path, json={"mode": "standard"})
        self.assertEqual(response.json()["printers"], {"ticket": "Office"})
        self.assertEqual(response.json()["mode"], "standard")
        response = self.owner.put(path, json={"name": "Changed", "printers": {"ticket": "bad\nprinter"}})
        self.assertEqual(response.status_code, 400)
        rows = self.get(self.owner, endpoint)
        self.assertEqual(next(x for x in rows if x["terminal_id"] == first["terminal_id"])["name"], "Front counter")
        self.assertEqual(next(x for x in rows if x["terminal_id"] == second["terminal_id"])["printers"], {})
        self.assertEqual(self.owner.put(endpoint + "/invalid", json={"mode": "standard"}).status_code, 400)
        self.assertEqual(self.owner.put(endpoint + "/00000000-0000-0000-0000-000000000000", json={}).status_code, 404)

    def test_terminal_connector_pairs_spools_once_and_preserves_print_authorization(self):
        from app import terminal_print_queue
        from uuid import uuid4

        endpoint = "/api/terminal-print"
        setup = "/api/settings/terminal-printers"
        first = self.post(self.owner, setup, {"name": "Front"})["terminal_id"]
        second = self.post(self.owner, setup, {"name": "Back"})["terminal_id"]
        other_admin_browser = self.client()
        other_admin_browser.cookies.set(self.main.COOKIE, self.owner.cookies.get(self.main.COOKIE))
        connector = self.client()
        front = self.post(self.owner, endpoint + f"/setup/{first}", {"action": "pair"})["code"]
        back = self.post(other_admin_browser, endpoint + f"/setup/{second}", {"action": "pair"})["code"]
        self.assertEqual(self.get(self.owner, endpoint + "/status"), {"mode": "standard"})

        def pair(code):
            reply = self.post(connector, endpoint + "/device/pair", {"code": code})
            self.post(connector, endpoint + "/device/pair", {"code": code}, 401)
            return {"Authorization": "Bearer " + reply["token"]}

        first_auth, second_auth = pair(front), pair(back)
        def poll(headers):
            response = connector.post(endpoint + "/device/poll", headers=headers, json={"printers": ["Office", "Thermal"]})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["job"]

        self.assertIsNone(poll(first_auth))
        self.assertIsNone(poll(second_auth))
        configured = {"mode": "configured", "printers": {"invoice": "Office", "ticket": "Office",
                      "receipt": "Thermal", "receipt_raw": "Thermal"}}
        for terminal in (first, second):
            self.assertEqual(self.owner.put(setup + "/" + terminal, json=configured).status_code, 200)
        cashier, _, _ = self.add_staff("paired-cashier", [(1, "sales")])
        cashier.cookies.set(terminal_print_queue.COOKIE, self.owner.cookies.get(terminal_print_queue.COOKIE),
                            path=endpoint)
        self.assertEqual(self.get(cashier, endpoint + "/status")["name"], "Front")
        self.post(cashier, endpoint + f"/setup/{first}", {"action": "disconnect"}, 403)
        job_path = endpoint + "/jobs"
        payload = {"path": "/print/1/invoice", "key": str(uuid4())}
        job = self.post(cashier, job_path, payload)
        self.assertEqual(job["state"], "queued")
        self.assertEqual(self.post(cashier, job_path, payload), job)
        self.assertIsNone(poll(second_auth))
        claimed = poll(first_auth)
        self.assertEqual(claimed["printer"], "Office")
        self.assertEqual(claimed["paper"], "letter")
        self.assertIn("500", claimed["html"])
        self.assertIn("<style>", claimed["html"])
        self.assertNotIn('href="/static/order-print.css"', claimed["html"])
        self.assertIsNone(poll(first_auth))
        status = job_path + "/" + job["id"]
        self.get(other_admin_browser, status, 404)
        result = {"id": job["id"], "state": "sent"}
        self.assertEqual(connector.post(endpoint + "/device/result", headers=second_auth, json=result).status_code, 404)
        self.assertEqual(connector.post(endpoint + "/device/result", headers=first_auth, json=result).status_code, 200)
        self.assertEqual(self.get(cashier, status)["state"], "sent")
        self.assertFalse(self.get(cashier, "/api/order/1")["ticket_is_printed"])

        self.post(cashier, job_path, {"path": "/print/1/invoice?format=original", "key": str(uuid4())}, 400)
        self.post(cashier, job_path, {"test": "invoice", "key": str(uuid4())}, 403)
        with sqlite3.connect(self.main.DB) as db:
            db.execute("UPDATE orders SET selling_location_id=? WHERE entity_id=1", (self.branch,))
        self.post(cashier, job_path, {"path": "/print/1/invoice", "key": str(uuid4())}, 403)
        with sqlite3.connect(self.main.DB) as db:
            db.execute("UPDATE orders SET selling_location_id=1 WHERE entity_id=1")

        ticket = self.post(cashier, job_path, {"path": "/print/1/ticket?format=current", "key": str(uuid4())})
        self.assertEqual(poll(first_auth)["paper"], "legal")
        with sqlite3.connect(self.main.DB) as db:
            db.execute("UPDATE terminal_print_jobs SET expires=0 WHERE id=?", (ticket["id"],))
        self.assertEqual(self.get(cashier, job_path + "/" + ticket["id"])["state"], "uncertain")
        self.assertFalse(self.get(cashier, "/api/order/1")["ticket_is_printed"])
        confirmed_ticket = self.post(cashier, job_path, {"path": "/print/1/ticket?format=current", "key": str(uuid4())})
        self.assertEqual(poll(first_auth)["id"], confirmed_ticket["id"])
        self.assertFalse(self.get(cashier, "/api/order/1")["ticket_is_printed"])
        self.assertEqual(connector.post(endpoint + "/device/result", headers=first_auth,
                                        json={"id": confirmed_ticket["id"], "state": "sent"}).status_code, 200)
        self.assertTrue(self.get(cashier, "/api/order/1")["ticket_is_printed"])

        # The two output paths share the original receipt reservation. A queued job
        # that was never claimed can be retried, while a claimed job is never replayed.
        self.post(cashier, "/api/staff/register", {"register_id": 1})
        with self.main.get_rw() as db:
            self.main.receipt_printing.create_intent(db, 1)
            db.execute("UPDATE payments SET source='clone' WHERE entity_id=1")
            db.execute("INSERT INTO settings(key,value,label,kind) VALUES('receipt_drawer','pin2','Drawer','text') ON CONFLICT(key) DO UPDATE SET value='pin2'")
        original = {"path": "/print/1/receipt", "initial": True, "key": str(uuid4())}
        receipt_job = self.post(cashier, job_path, original)
        self.assertEqual(receipt_job["state"], "queued")
        duplicate = self.post(cashier, job_path, {**original, "key": str(uuid4())})
        self.assertEqual(duplicate["state"], "uncertain")
        self.assertEqual(self.owner.put(setup + "/" + first, json={"mode": "standard"}).status_code, 200)
        self.assertIsNone(poll(first_auth))
        self.assertEqual(self.get(cashier, job_path + "/" + receipt_job["id"])["state"], "failed")
        self.assertEqual(self.get(cashier, endpoint + "/status")["printers"]["receipt"], "Thermal")
        self.assertEqual(self.owner.put(setup + "/" + first, json={"mode": "configured"}).status_code, 200)
        retry = self.post(cashier, job_path, {**original, "key": str(uuid4())})
        self.assertEqual(retry["state"], "queued")
        from base64 import b64decode
        original_data = b64decode(poll(first_auth)["raw"])
        self.assertIn(b"500", original_data)
        self.assertEqual(original_data.count(b"\x1bp"), 1)
        self.post(self.owner, endpoint + f"/setup/{first}", {"action": "disconnect"})
        self.assertEqual(connector.post(endpoint + "/device/poll", headers=first_auth, json={"printers": []}).status_code, 401)
        with self.main.get_db() as db:
            self.assertEqual(self.main.receipt_printing.status(db, 1), "uncertain")

    def test_browser_ticket_preview_requires_confirmation_to_mark_printed(self):
        worker, _, _ = self.add_staff("ticket-cashier", [(1, "sales")])
        other_branch, _, _ = self.add_staff("ticket-other", [(self.branch, "sales")])
        endpoint = "/api/order/1/ticket-printed"
        preview = worker.get("/print/1/ticket?format=current")
        self.assertEqual(preview.status_code, 200)
        self.assertIn('id="ticket-print-confirmation" data-order="1"', preview.text)
        self.assertIn("Skip future confirmations on this browser", preview.text)
        self.assertFalse(self.get(worker, "/api/orders")["rows"][0]["ticket_is_printed"])
        self.post(other_branch, endpoint, {"printed": True}, 403)
        self.post(worker, endpoint, {"printed": False}, 400)
        self.assertFalse(self.get(worker, "/api/order/1")["ticket_is_printed"])
        self.assertTrue(self.post(worker, endpoint, {"printed": True})["ticket_is_printed"])
        self.assertTrue(self.get(worker, "/api/orders")["rows"][0]["ticket_is_printed"])
        before = self.get(worker, "/api/order/1")["printed_on"]
        self.assertTrue(before)
        self.post(worker, endpoint, {"printed": True})
        self.assertEqual(self.get(worker, "/api/order/1")["printed_on"], before)
        self.assertNotIn('id="confirm-ticket-printed"', worker.get("/print/1/ticket?format=current").text)

    def test_store_directory_is_admin_only_and_updates_effective_contact_details(self):
        path = "/api/admin/locations"
        admin, _, _ = self.add_staff("directory-admin", [], "admin")
        manager, _, _ = self.add_staff("directory-manager", [(1,"manager")])
        self.get(manager,path,403)
        self.post(manager,path,dict(code="NO",name="No"),403)
        self.post(admin,"/api/staff/location",{"location_id":1})
        self.post(self.owner,"/api/staff/location",{"location_id":self.branch})
        self.post(self.owner,"/api/location/settings",{"display_time_zone":"America/Chicago"})
        def entry(loc):
            return next(r for r in self.get(admin,path)["rows"] if r["id"]==loc)
        row = entry(self.branch)
        self.assertNotIn("settings", row)
        self.assertEqual(row["defaults"]["shop_addr1"],"")
        contacts = dict(shop_addr1="12 Main St",shop_addr2="West Point, VA 23181",
                        shop_phone="804-555-0100",shop_email="west@example.test",
                        shop_website="example.test/west",hours="Mon–Fri 9–5\nSaturday 9–12")
        profile = dict(id=self.branch,name="West Point",code=row["code"],contacts=contacts)
        self.post(admin,path,profile)
        self.assertEqual(entry(self.branch)["contacts"],contacts)
        self.assertEqual(self.get(admin,"/api/staff/session")["location"],1)
        with self.main.get_db() as db:
            effective=self.main.read_settings(db,location=self.branch)
            self.assertEqual(effective["display_time_zone"],"America/Chicago")
            self.assertEqual({k:effective[k] for k in contacts},contacts)
            self.assertEqual(self.main.directions_origin(db,self.branch),"12 Main St, West Point, VA 23181")
            self.assertIn("10 Shop Lane",self.main.directions_origin(db,1))
        for invalid in ({"shop_email":"bad"},{"shop_website":"javascript:alert(1)"},{"tax_rate":"0"}):
            self.post(admin,path,dict(profile,name="Rejected",contacts=invalid),400)
        self.assertEqual(entry(self.branch)["name"],"West Point")
        self.post(admin,path,dict(profile,contacts={"shop_email":None}))
        self.assertNotIn("shop_email",entry(self.branch)["contacts"])
        self.assertEqual(entry(self.branch)["contacts"]["hours"],contacts["hours"])
        new=self.post(admin,path,dict(name="Another store",code="THIRD",contacts=contacts))["id"]
        self.assertEqual(entry(new)["contacts"],contacts)

    def test_location_time_zone_applies_to_manual_time_and_printed_timecards(self):
        from app import timeclock_api as clock

        owner = self.owner
        worker, worker_id, _ = self.add_staff("local-clock", [(self.branch, "time_self")])
        base = "/api/timeclock/"
        self.assertEqual(self.get(owner, "/api/staff/session")["time_zone"], "America/New_York")
        self.post(owner, "/api/staff/location", {"location_id": self.branch})
        self.post(owner, "/api/location/settings", {"display_time_zone": "Mars/Olympus"}, 400)
        self.post(owner, "/api/location/settings", {"display_time_zone": "America/Los_Angeles"})
        self.assertEqual(self.get(worker, "/api/staff/session")["time_zone"], "America/Los_Angeles")
        self.post(worker, "/api/location/settings", {"display_time_zone": "Pacific/Honolulu"}, 403)

        schedule = self.post(owner, base + "schedule", {
            "name": "UTC schedule", "employer": "Fixture Florist", "zone": "UTC",
            "jurisdiction": "US-SC", "currency": "USD", "frequency": "weekly", "anchor": "2026-01-01",
        })["id"]
        self.post(owner, base + "profile", {"worker": worker_id, "enabled": True, "schedule": schedule,
                                          "relationship": "employee", "basis": "hourly"})
        shift = {"worker": worker_id, "location": self.branch, "display_zone": "America/Los_Angeles",
                 "started": "2026-11-01T01:10", "ended": "2026-11-01T02:10", "reason": "Local shift"}
        with patch.object(clock, "time", return_value=1793610000):
            self.assertIn("occurs twice", self.post(owner, base + "manual", shift, 400)["error"])
            self.assertIn("does not exist", self.post(owner, base + "manual", {
                **shift, "started": "2026-03-08T02:30", "ended": "2026-03-08T03:30",
            }, 400)["error"])
            self.post(owner, base + "manual", {**shift, "display_zone": "America/New_York"}, 409)
            saved = self.post(owner, base + "manual", {**shift, "started_occurrence": "first",
                "breaks": [{"kind": "unpaid", "started": "2026-11-01T01:30", "started_occurrence": "second",
                            "ended": "2026-11-01T01:40", "ended_occurrence": "second"}]})
            view = self.get(worker, base + "mine?date=2026-11-01")
            card = next(c for c in view["cards"] if c["id"] == saved["card"])
            self.assertEqual((card["zone"], card["display_zone"]), ("UTC", "America/Los_Angeles"))
            self.assertEqual(card["started"], clock.tc.timestamp("2026-11-01T08:10:00Z"))
            self.assertEqual((card["ended"] - card["started"], card["unpaid_break"]), (7200, 600))
            weekly = self.get(owner, base + "weekly?week=2026-11-01&worker=" + str(worker_id))
            self.assertIn(f'data-time-day="2026-11-01" data-worker="{worker_id}"', weekly["weekly_grid"])
            self.assertIn(f'data-time-edit="{card["id"]}"', weekly["weekly_grid"])
            self.assertNotIn("data-time-day=", view["weekly_grid"])
            printout = worker.get(base + "print?date=2026-11-01")
            self.assertEqual(printout.status_code, 200)
            self.assertIn("01:10 AM PDT", printout.text)
            self.assertIn("02:10 AM PST", printout.text)
            review = self.get(owner, "/api/payroll?schedule=" + str(schedule) + "&date=2026-11-01")
            worker_row = next(row for row in review["captured"]["workers"] if row["worker"] == worker_id)
            self.assertEqual(worker_row["cards"][0]["display_zone"], "America/Los_Angeles")


    def test_timeclock_shared_terminal_uses_worker_identity_and_replays_one_punch(self):
        from app import timeclock_api
        owner = self.owner
        cashier, cashier_id, _ = self.add_staff("clock-cashier", [(1, "sales")])
        worker_client, worker, worker_profile = self.add_staff("clock-worker", [(1, "timeclock_only")])
        self.post(owner, "/api/admin/staff", {**worker_profile, "id": worker, "password": None,
                  "email": "clock@example.test"})
        manager, _, _ = self.add_staff("clock-approver", [(1, "time_approve")])
        base = "/api/timeclock/"
        schedule = self.post(owner, base + "schedule", {
            "name": "Weekly", "employer": "Fixture Florist", "zone": "America/New_York",
            "jurisdiction": "US-SC", "currency": "USD", "frequency": "weekly", "anchor": "2026-11-09",
        })["id"]
        self.post(owner, base + "profile", {
            "worker": worker, "relationship": "employee", "basis": "hourly", "enabled": True, "schedule": schedule,
        })
        before = self.get(cashier, "/api/staff/session")
        cookie = cashier.cookies.get(self.main.COOKIE)
        verification = {"username": "CLOCK@example.test", "password": "staff permanent password"}
        self.post(cashier, base + "verify", {**verification, "password": "wrong"}, 401)
        self.get(worker_client, "/api/orders", 403)
        self.get(cashier, base + "dashboard", 403)
        self.get(manager, base + "dashboard?location=" + str(self.branch), 403)
        self.get(manager, base + "settings", 403)
        with patch.object(timeclock_api, "time", return_value=1794652200) as clock:
            own = self.post(worker_client, base + "verify", {"self": True, "worker": cashier_id})
            self.assertEqual(own["worker"], "clock-worker")
            self.post(worker_client, base + "cancel", {"nonce": own["nonce"]})
            auth = self.post(cashier, base + "verify", verification)
            self.assertEqual(auth["actions"], ["in"])
            self.assertIn("clock-worker", auth["weekly_grid"])
            self.assertNotIn("clock-cashier", auth["weekly_grid"])
            self.assertNotIn("data-time-edit", auth["weekly_grid"])
            browse = {"nonce": auth["nonce"], "week": auth["week"]["previous"], "worker": cashier_id}
            self.post(owner, base + "week", browse, 403)
            previous = self.post(cashier, base + "week", browse)
            self.assertIn("clock-worker", previous["weekly_grid"])
            self.assertNotIn("clock-cashier", previous["weekly_grid"])
            self.assertNotIn("data-time-day", previous["weekly_grid"])
            self.assertIn("Mon Nov 02", previous["weekly_grid"])
            self.assertEqual(previous["week"]["next"], auth["week"]["start_day"])
            self.post(cashier, base + "week", dict(browse, week="2026-11-16"), 400)
            request = {"nonce": auth["nonce"], "request_key": "one", "action": "in"}
            self.post(owner, base + "punch", request, 403)
            saved = self.post(cashier, base + "punch", request)
            self.post(cashier, base + "week", browse, 403)
            self.assertEqual(self.post(cashier, base + "punch", request), saved)
            self.post(cashier, base + "punch", {**request, "request_key": "other"}, 403)
            self.post(cashier, base + "punch", {**request, "action": "out"}, 403)
            card = saved["card"]
            data = self.get(manager, base + "dashboard")
            self.assertEqual([(item["worker"], item["status"]) for item in data["live"]], [(worker, "working")])
            self.get(cashier, base + f"history?card={card}", 403)
            history = self.get(worker_client, base + f"history?card={card}")
            self.assertEqual(history[0]["actor"], worker)
            import json
            self.assertEqual(json.loads(history[0]["after_data"])["terminal"]["staff"], cashier_id)
            clock.return_value += 60
            auth = self.post(cashier, base + "verify", verification)
            clock.return_value += 91
            self.post(cashier, base + "week", dict(browse, nonce=auth["nonce"]), 403)
            self.post(cashier, base + "punch", {"nonce": auth["nonce"], "request_key": "expired", "action": "out"}, 403)
            actions = (("break_unpaid", 150), ("break_end", 1800), ("out", 600))
            for action, elapsed in actions:
                clock.return_value += elapsed
                client = worker_client if action == "out" else cashier
                auth = self.post(client, base + "verify", {"self": True} if action == "out" else verification)
                self.post(client, base + "punch", {"nonce": auth["nonce"], "request_key": action, "action": action})
            self.assertEqual(self.get(worker_client, base + "mine")["cards"][0]["unpaid_break"], 1800)
        self.assertEqual(cashier.cookies.get(self.main.COOKIE), cookie)
        self.assertEqual(self.get(cashier, "/api/staff/session"), before)

    def test_timeclock_corrections_rates_and_pay_period_exports(self):
        import csv
        from io import StringIO
        owner = self.owner
        worker_client, worker, _ = self.add_staff("hours-worker", [(1, "timeclock_only")])
        salary_client, salaried, _ = self.add_staff("salary-worker", [(1, "timeclock_only")])
        contractor_client, contractor, _ = self.add_staff("contractor-worker", [(1, "timeclock_only")])
        base = "/api/timeclock/"
        schedule = self.post(owner, base + "schedule", {
            "name": "Test payroll", "employer": "Fixture Florist", "zone": "America/New_York",
            "jurisdiction": "US-SC", "currency": "USD", "frequency": "custom", "anchor": "2026-01-01",
        })["id"]
        for uid, basis, relationship in ((worker, "hourly", "employee"), (salaried, "salary", "employee"),
                                         (contractor, "flat", "contractor")):
            self.post(owner, base + "profile", {
                "worker": uid, "relationship": relationship, "basis": basis, "enabled": True, "schedule": schedule,
            })
        self.post(owner, base + "job", {"worker": contractor, "name": "Wedding"})
        for payload in ({"worker": worker, "unit": "hour", "amount": "15.50"},
                        {"worker": salaried, "unit": "annual", "amount": "52000"},
                        {"worker": contractor, "unit": "job", "amount": "250", "job": "Wedding"}):
            self.post(owner, base + "rate", {**payload, "starts": "2026-01-01"})
        replacement = {"worker": worker, "unit": "hour", "amount": "20", "starts": "2026-01-04"}
        self.post(owner, base + "rate", replacement, 409)
        self.post(owner, base + "rate", {**replacement, "supersede": True})
        ids = []
        for uid in (worker, salaried, contractor):
            ids.append(self.post(owner, base + "manual", {"worker": uid, "location": 1,
                "started": "2026-01-03T23:00:00-05:00", "ended": "2026-01-04T01:00:00-05:00",
                "job": "Wedding" if uid == contractor else "", "reason": "Imported signed timecard."})["card"])
        p = self.post(owner, base + "period", {
            "schedule": schedule, "start_day": "2026-01-01", "end_day": "2026-01-10",
        })["id"]
        self.post(owner, base + "period", {
            "schedule": schedule, "start_day": "2026-01-11", "end_day": "2026-01-20",
        })
        grid = self.get(owner, base + "weekly?week=2026-01-07")["weekly_grid"]
        self.assertIn("Period ends 2026-01-10", grid)
        self.assertIn("Through 2026-01-20", grid)
        self.assertIn("2:00 (2.00 h)", grid)
        self.assertIn("salary-worker", grid)
        self.post(owner, base + "close", {"id": p}, 409)
        self.assertEqual(len(self.post(owner, base + "approve", {"cards": [{"id": cid, "revision": 1} for cid in ids]})["approved"]), 3)
        change = {"card": ids[0], "revision": 1, "started": "2026-01-03T23:00:00-05:00",
                  "ended": "2026-01-04T02:00:00-05:00", "reason": "Forgot the final hour."}
        requested = self.post(worker_client, base + "request", change)["id"]
        self.post(owner, base + "review", {"id": requested, "approve": True})
        self.assertTrue(self.post(owner, base + "approve", {"cards": [{"id": ids[0], "revision": 1}]})["skipped"])
        self.post(owner, base + "approve", {"cards": [{"id": ids[0], "revision": 2}]})
        self.post(owner, base + "close", {"id": p})
        exports = self.get(owner, base + f"exports?period={p}")
        employee = next(item["id"] for item in exports if item["kind"] == "employees")
        vendor = next(item["id"] for item in exports if item["kind"] == "contractors")
        url = base + f"download?export={employee}"
        before = owner.get(url).text
        employee_rows = list(csv.DictReader(StringIO(before)))
        self.assertEqual([(r["Rate amount"], r["Paid seconds"]) for r in employee_rows if r["Worker ID"] == str(worker)],
                         [("15.50", "3600"), ("20", "7200")])
        estimate = self.get(worker_client, base + "mine?week=2026-01-04")["pay_period"]
        self.assertEqual((estimate["paid"], estimate["earnings"]), (10800, "55.50"))
        estimate = self.get(salary_client, base + "mine?week=2026-01-04")["pay_period"]
        self.assertEqual((estimate["rates"][0]["amount"], estimate["earnings"]), ("52000", None))
        self.assertIn("custom pay schedule", estimate["earnings_note"])
        estimate = self.get(contractor_client, base + "mine?week=2026-01-04")["pay_period"]
        self.assertEqual((estimate["rates"][0]["amount"], estimate["earnings"]), ("250", None))
        self.assertIn("job completion", estimate["earnings_note"])
        self.assertTrue(all(r["Rate amount"] == "52000" and not r["Straight-time estimate"]
                            for r in employee_rows if r["Worker ID"] == str(salaried)))
        contract_rows = list(csv.DictReader(StringIO(owner.get(base + f"download?export={vendor}").text)))
        self.assertEqual({(r["Worker"], r["Rate amount"], r["Job"], r["Straight-time estimate"]) for r in contract_rows},
                         {("contractor-worker", "250", "Wedding", "")})
        self.get(worker_client, url, 403)
        self.post(owner, base + "manual", {**change, "worker": worker, "revision": 2}, 409)
        self.post(owner, base + "reopen", {"id": p, "reason": "Bookkeeper requested correction."})
        self.assertEqual(owner.get(url).text, before)

    def test_worker_timesheet_history_pay_estimate_and_break_policy(self):
        from app import timeclock_api
        base = "/api/timeclock/"
        worker, worker_id, _ = self.add_staff("clock-sales-contractor", [(1, "sales"), (1, "time_self")])
        admin, _, _ = self.add_staff("clock-admin", [(1, "sales")], company="admin")
        schedule = self.post(self.owner, base + "schedule", {
            "name": "Biweekly", "employer": "Fixture Florist", "zone": "America/New_York",
            "jurisdiction": "US-SC", "currency": "USD", "frequency": "biweekly", "anchor": "2026-11-02",
        })["id"]
        self.post(self.owner, base + "profile", {"worker": worker_id, "relationship": "contractor",
                                               "basis": "hourly", "enabled": True, "schedule": schedule})
        assigned = next(account for account in self.get(self.owner, base + "settings")["staff"] if account["id"] == worker_id)
        self.assertEqual([location["id"] for location in assigned["clock_locations"]], [1])
        self.get(worker, "/api/orders")
        self.post(self.owner, base + "rate", {"worker": worker_id, "unit": "hour",
                                             "amount": "20", "starts": "2026-01-01"})
        self.post(worker, base + "break_policy", {"paid": True, "unpaid": False}, 403)
        self.post(admin, base + "break_policy", {"paid": True, "unpaid": False}, 403)
        self.post(self.owner, base + "break_policy", {"paid": True, "unpaid": False})
        verification = {"username": "clock-sales-contractor", "password": "staff permanent password"}
        with patch.object(timeclock_api, "time", return_value=timeclock_api.tc.timestamp("2026-11-14T09:00:00-05:00")) as clock:
            historical = self.post(self.owner, base + "manual", {
                "worker": worker_id, "location": 1, "started": "2026-11-05T09:00:00-05:00",
                "ended": "2026-11-05T13:00:00-05:00", "reason": "Signed timesheet.",
            })["card"]

            def auth():
                return self.post(worker, base + "verify", verification)

            def punch(action, challenge, expected=200):
                return self.post(worker, base + "punch", {
                    "nonce": challenge["nonce"], "request_key": action, "action": action,
                }, expected)

            punch("in", auth())
            clock.return_value += 3600
            challenge = auth()
            self.assertEqual(challenge["actions"], ["break_paid", "out"])
            punch("break_unpaid", challenge, 409)
            punch("break_paid", challenge)
            self.post(self.owner, base + "break_policy", {"paid": False, "unpaid": True})
            clock.return_value += 600
            challenge = auth()
            self.assertEqual(challenge["actions"], ["break_end", "out"])
            punch("break_end", challenge)
            clock.return_value += 1800
            punch("break_unpaid", auth())
            clock.return_value += 1200
            punch("out", auth())
            current = self.get(worker, base + "mine")
            self.assertEqual(current["week"]["paid"], 6000)
            for grid in (current["weekly_grid"], auth()["weekly_grid"]):
                self.assertIn("Mon Nov 09", grid)
                self.assertIn("Sun Nov 15", grid)
                self.assertIn("1:40 (1.67 h)", grid)
                self.assertIn("5:40 (5.67 h)", grid)
                self.assertIn("Period ends 2026-11-15", grid)
                self.assertNotIn("sheet-shift sheet-corrected", grid)
                self.assertNotIn("113.33", grid)
            report = self.get(admin, base + "weekly?week=2026-11-05")
            self.assertIn('data-time-edit="' + str(historical) + '"', report["weekly_grid"])
            self.assertIn("sheet-shift sheet-corrected", report["weekly_grid"])
            printed = admin.get(base + "weekly-print?week=2026-11-05")
            self.assertEqual(printed.status_code, 200)
            self.assertIn("sheet-shift sheet-corrected", printed.text)
            self.assertIn("<details open>", printed.text)
            self.assertNotIn("data-time-edit", current["weekly_grid"])
            self.assertIn("sheet-shift sheet-corrected", self.get(worker, base + "mine?week=2026-11-05")["weekly_grid"])
            self.assertEqual(current["week"]["worked"], 5400)
            self.assertEqual(current["pay_period"]["paid"], 20400)
            self.assertEqual(current["pay_period"]["earnings"], "113.33")
            self.assertEqual(current["pay_period"]["rates"], [{"currency": "USD", "unit": "hour", "amount": "20"}])
            previous = self.get(worker, base + "mine?week=" + current["week"]["previous"])
            self.assertEqual(previous["week"]["paid"], 14400)
            self.assertEqual(previous["week"]["next"], current["week"]["start_day"])
            self.assertEqual([card["id"] for card in previous["cards"]], [historical])
            printout = worker.get(base + "print?scope=period")
            self.assertEqual(printout.status_code, 200)
            self.assertIn("Pay period timesheet", printout.text)
            self.assertIn("USD 113.33", printout.text)
            self.assertIn("clock-sales-contractor", printout.text)
            self.assertNotIn("clock-admin", printout.text)
            self.assertEqual(admin.get(base + "print?worker=" + str(worker_id)).status_code, 404)

    def test_payroll_lifecycle_and_personal_history_with_scoped_access(self):
        from app import timeclock_api as clock

        base, payroll = "/api/timeclock/", "/api/payroll"
        worker, worker_id, _ = self.add_staff("payroll-worker", [(1, "time_self"), (self.branch, "time_self")])
        peer, peer_id, _ = self.add_staff("payroll-peer", [(1, "time_self")])
        bookkeeper, _, _ = self.add_staff("payroll-bookkeeper", [(location, permission)
            for location in (1, self.branch) for permission in ("payroll_view", "payroll_prepare", "payroll_export")],
            company="bookkeeper")
        restricted, _, _ = self.add_staff("payroll-location", [(1, "payroll_view"), (1, "payroll_export")])
        unassigned, _, _ = self.add_staff("payroll-unassigned", [], company="bookkeeper")
        schedule = self.post(self.owner, base + "schedule", {
            "name": "Fixture semi-monthly", "employer": "Example Florist", "zone": "UTC",
            "jurisdiction": "US-SC", "currency": "USD", "frequency": "semimonthly",
            "anchor": "2026-11-01", "semimonthly_day": 5, "pay_lag": 2,
        })["id"]
        self.post(self.owner, base + "profile", {"worker": worker_id, "relationship": "employee",
                  "basis": "hourly", "enabled": True, "schedule": schedule})
        self.post(self.owner, base + "profile", {"worker": peer_id, "relationship": "employee",
                  "basis": "hourly", "enabled": True, "schedule": schedule})
        self.post(self.owner, base + "rate", {"worker": worker_id, "unit": "hour", "amount": "20", "starts": "2026-11-01"})
        self.post(self.owner, payroll, {"action": "configure", "schedule": schedule, "employer_key": "fixture",
                  "overtime": "standard", "independent": True})
        self.post(self.owner, payroll, {"action": "worker", "worker": worker_id, "external_id": "=fixture-worker",
                  "overtime_eligible": 1})
        ids = []
        with patch.object(clock, "time", return_value=clock.tc.timestamp("2026-12-06T18:00:00Z")):
            for day in range(2, 7):
                location = self.branch if day == 6 else 1
                response = self.post(self.owner, base + "manual", {"worker": worker_id, "location": location,
                    "started": f"2026-11-0{day}T08:00:00Z",
                    "ended": f"2026-11-0{day}T" + ("12:00:00Z" if day == 6 else "17:30:00Z"),
                    "reason": "Fixture punch"})
                ids.append(response["card"])
            self.post(self.owner, base + "approve", {"cards": [{"id": identifier, "revision": 1} for identifier in ids]})
            query = f"?schedule={schedule}&date=2026-11-06"
            payroll_view = self.get(bookkeeper, payroll + query)
            self.assertEqual(payroll_view["previous"], "2026-11-05")
            self.assertEqual(payroll_view["next"], "2026-12-01")
            self.assertEqual(payroll_view["captured"]["totals"]["gross"], 10000)
            saved_worker = payroll_view["captured"]["workers"][0]
            self.assertEqual(saved_worker["overtime"], 7200)
            self.assertEqual(saved_worker["regular"], 7200)
            self.assertEqual(self.get(self.owner, f"{payroll}?schedule={schedule}&date=2026-11-05")
                             ["captured"]["totals"]["gross"], 76000)
            self.get(unassigned, payroll, 403)
            self.get(worker, payroll, 403)
            limited = self.get(restricted, payroll + query)
            self.assertFalse(limited["full"])
            self.assertFalse(limited["can"]["payroll_export"])
            self.assertEqual(limited["captured"]["totals"]["paid"], 0)
            personal = self.get(worker, base + "mine?view=period&date=2026-11-06")
            self.assertEqual([card["id"] for card in personal["cards"]], [ids[-1]])
            self.assertEqual(personal["range"]["previous"], "2026-11-05")
            earlier = self.get(worker, base + "mine?view=period&date=" + personal["range"]["previous"])
            self.assertEqual(len(earlier["cards"]), 4)
            self.assertEqual(earlier["range"]["next"], "2026-11-06")
            self.get(peer, base + f"history?card={ids[-1]}", 403)
            self.assertIn("Pay period timesheet", worker.get(base + "print?view=period&date=2026-11-06").text)

            fields = {"schedule": schedule, "date": "2026-11-06"}
            self.post(restricted, payroll, {**fields, "action": "prepare"}, 403)
            run = self.post(bookkeeper, payroll, {**fields, "action": "prepare"})["run"]
            revision = self.get(bookkeeper, payroll + query)["run"]
            approve = {**fields, "action": "approve", "run": run, "digest": revision["digest"]}
            self.post(bookkeeper, payroll, approve, 403)
            self.post(self.owner, payroll, {"action": "worker", "worker": worker_id, "external_id": "changed-id",
                                              "overtime_eligible": 1})
            self.post(self.owner, payroll, approve, 409)
            self.post(self.owner, payroll, {"action": "worker", "worker": worker_id, "external_id": "=fixture-worker",
                                              "overtime_eligible": 1})
            self.post(self.owner, payroll, approve)
            self.post(self.owner, payroll, approve)
            url = f"{payroll}?download={run}&kind=employees"
            self.get(restricted, url, 403)
            response = bookkeeper.get(url)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertIn("Gross wages,14400,100.00", response.text)
            self.assertIn("'=fixture-worker", response.text)
            self.assertEqual(bookkeeper.get(url).content, response.content)
            self.post(self.owner, payroll, {**fields, "action": "submit", "run": run, "provider_ref": "fixture-1"})
            self.post(self.owner, payroll, {**approve, "action": "close"}, 409)
            self.post(self.owner, payroll, {**fields, "action": "paid", "run": run,
                                           "confirmed": True, "paid_on": "2026-12-03", "actual_cents": 10000})
            self.assertIsNone(self.get(self.owner, payroll + query)["period"]["closed"])
            self.post(bookkeeper, payroll, {**approve, "action": "close"}, 403)
            self.assertTrue(self.post(self.owner, payroll, {**approve, "action": "close"})["closed"])
            self.post(self.owner, base + "reopen", {"id": revision["period"], "reason": "Test"}, 409)
            self.post(worker, base + "request", {"card": ids[-1], "revision": 1, "payroll_review": True,
                      "started": "2026-11-06T08:00:00Z", "ended": "2026-11-06T12:15:00Z",
                      "reason": "A quarter hour is missing."})
            disputed = self.get(worker, base + "mine?view=period&date=2026-11-06")
            self.assertTrue(disputed["cards"][0]["locked"])
            self.assertEqual(disputed["corrections"][0]["status"], "payroll_review")
            self.assertEqual(self.get(bookkeeper, payroll + query)["discrepancies"][0]["worker"], worker_id)
            self.post(self.owner, base + "review", {"id": disputed["corrections"][0]["id"], "approve": True,
                      "note": "Use a linked adjustment."})
            adjustment = self.post(bookkeeper, payroll, {**fields, "action": "adjustment", "run": run})["run"]
            self.assertNotEqual(adjustment, run)
            self.post(bookkeeper, payroll, {**fields, "action": "line", "run": adjustment,
                      "worker": worker_id, "code": "Time adjustment", "seconds": 900, "cents": 750,
                      "reason": "Approved missing time."})
            self.post(bookkeeper, payroll, {**fields, "action": "prepare", "run": adjustment})
            latest = self.get(self.owner, payroll + query)["run"]
            self.post(self.owner, payroll, {**fields, "action": "approve", "run": adjustment, "digest": latest["digest"]})
            exported = bookkeeper.get(f"{payroll}?download={adjustment}&kind=employees")
            self.assertIn("Time adjustment,900,7.50", exported.text)
            self.assertEqual(bookkeeper.get(url).content, response.content)
            with sqlite3.connect(self.main.DB) as db:
                db.executemany("""INSERT INTO time_corrections(worker,location,schedule,relationship,started,
                    ended,job,invoice,reason,status,submitted) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    [(worker_id, self.branch, schedule, "employee", clock.tc.timestamp("2026-11-07T12:00:00Z"),
                      clock.tc.timestamp("2026-11-07T13:00:00Z"), "", "", f"Fixture note {index}",
                      "returned", index) for index in range(109)])
                db.executescript(Path("src/schema_reference.sql").read_text())
            page = self.get(worker, base + "mine?view=period&date=2026-11-06&corrections_page=5")
            self.assertEqual(len(page["corrections"]), 10)
            self.assertFalse(page["more_corrections"])

            backup = self.owner.get("/api/admin/backup/download?category=records")
            self.assertEqual(backup.status_code, 200, backup.text if backup.status_code != 200 else "")
            headers = {"Content-Type": "application/zip"}
            summary = self.owner.post("/api/admin/backup/preview", content=backup.content, headers=headers)
            self.assertEqual(summary.status_code, 200, summary.text)
            restored = self.owner.post("/api/admin/backup/restore?category=records", content=backup.content,
                                      headers={**headers, "X-POS-Restore": "replace", "X-POS-Backup-Digest": summary.json()["digest"]})
            self.assertEqual(restored.status_code, 200, restored.text)
            self.assertEqual(self.owner.post("/login", data={"username": "admin",
                             "password": "owner password long"}).status_code, 303)
            self.assertEqual(self.owner.get(url).content, response.content)
            self.assertEqual(bookkeeper.post("/login", data={"username": "payroll-bookkeeper",
                             "password": "staff permanent password"}).status_code, 303)
            self.get(bookkeeper, payroll + query, 403)

    def test_display_preferences_follow_only_the_signed_in_staff_account(self):
        route = "/api/staff/display"
        session = "/api/staff/session"
        cashier, _, _ = self.add_staff("display-cashier", [(1,"sales"), (self.branch,"sales")])
        defaults = {"text_size":100, "bold":True}
        selected = {"text_size":150, "bold":False}
        self.assertEqual(self.get(cashier, session)["display"], defaults)
        self.assertEqual(self.post(cashier, route, selected)["display"], selected)
        self.assertEqual(self.get(self.owner, session)["display"], defaults)
        self.post(cashier, route, {**selected, "staff_id":1}, 400)
        self.post(cashier, route, {**selected, "text_size":300}, 400)
        self.post(cashier, route, {**selected, "bold":"true"}, 400)
        self.post(cashier, "/api/staff/location", {"location_id":self.branch})
        self.assertEqual(self.get(cashier, session)["display"], selected)
        fresh = self.client()
        reply = fresh.post("/login", data={"username":"display-cashier", "password":"staff permanent password"})
        self.assertEqual(reply.headers["location"], "/")
        self.assertEqual(self.get(fresh, session)["display"], selected)
        self.post(fresh, route, defaults)
        self.assertEqual(self.get(cashier, session)["display"], defaults)
        self.assertEqual(self.client().post(route, json=selected).status_code, 303)

    def test_collection_customer_lookup_uses_verified_open_invoices_across_branches(self):
        collector, _, _ = self.add_staff("collector", [(self.branch,"collect")])
        sales, _, _ = self.add_staff("non-collector", [(1,"sales")])
        root = "/api/collections/accounts"
        body = {"items":[{"name":"Flowers","price":"20"}], "delivery_charge":"0",
                "order_type":"Walk-In / Taken", "charge_to_house_account":True}
        first = self.post(self.owner, "/api/orders", {**body, "new_customer":{
            "name":"Account Buyer", "company":"Magnolia Hall", "email":"buyer@example.test", "phone":"(803) 555-0123"}})
        customer_id = self.get(self.owner, f"/api/order/{first['entity_id']}")["customer_id"]
        second = self.post(self.owner, "/api/orders", {**body, "customer_id":customer_id})
        self.post(self.owner, "/api/orders", {**body, "customer_id":customer_id, "charge_to_house_account":False,"payment_method":"cash"})
        other = self.post(self.owner, "/api/orders", {**body, "new_customer":{"name":"Unrelated Buyer"}})
        self.assertNotEqual(other["entity_id"], first["entity_id"])
        self.get(sales, root + "?q=Magnolia", 403)
        self.get(sales, f"{root}/{customer_id}", 403)
        for query in ("Account", "Magnolia", "buyer%40example.test", "803555"):
            matches = self.get(collector, root + "?q=" + query)["rows"]
            self.assertEqual([row["customer_id"] for row in matches], [customer_id])
            self.assertEqual(set(matches[0]), {"customer_id", "name", "company", "email", "phone"})
        self.get(collector, root + "?q=a", 400)
        self.get(collector, root + "/999999", 404)
        rows = self.get(collector, f"{root}/{customer_id}")["rows"]
        self.assertEqual([row["entity_id"] for row in rows], [first["entity_id"], second["entity_id"]])
        self.assertEqual(rows[0]["open_balance"], 21.4)
        self.assertTrue(rows[0]["house_account_due_date"])
        self.post(self.owner, "/api/staff/location", {"location_id":self.branch})
        register = self.post(self.owner, "/api/admin/registers", {"name":"Collecting register","settings":{}})["id"]
        self.post(collector, "/api/staff/register", {"register_id":register})
        self.post(collector, f"/api/collections/{first['entity_id']}",
                  {"amount":"21.40", "method":"check", "request_key":"account-lookup-payment"})
        rows = self.get(collector, f"{root}/{customer_id}")["rows"]
        self.assertEqual([row["entity_id"] for row in rows], [second["entity_id"]])
        direct = self.get(collector, "/api/collections/lookup?reference=" + first["increment_id"])
        self.assertEqual(direct["open_balance"], 0)

    def test_collection_invoice_expansion_shows_recipient_costs_and_enforces_account_scope(self):
        collector, _, _ = self.add_staff("detail-collector", [(self.branch, "collect")])
        sales, _, _ = self.add_staff("detail-sales", [(1, "sales")])
        body = {"items": [{"name": "Roses <large>", "qty": 2, "price": "20"},
                          {"name": "Card", "price": "5"}], "delivery_charge": "0",
                "order_type": "Phone / Delivery", "charge_to_house_account": True,
                "recipient_name": "Jordan Example", "shipping_address": "42 Recipient Lane",
                "recipient_phone": "8035550199", "new_customer": {"name": "Invoice Buyer"}}
        created = self.post(self.owner, "/api/orders", body)
        eid = created["entity_id"]
        order = self.get(self.owner, f"/api/order/{eid}")
        account_id = order["customer_id"]
        endpoint = f"/api/collections/accounts/{account_id}/invoices/{eid}"
        result = self.get(collector, endpoint)
        self.assertIn("Jordan Example", result["recipient"])
        self.assertIn("42 Recipient Lane", result["recipient"])
        self.assertEqual([row["name"] for row in result["items"]], ["Roses <large>", "Card"])
        self.assertEqual((result["items"][0]["qty"], result["items"][0]["price"]), (2, 20))
        self.assertEqual(result["items"][0]["row_total"], order["items"][0]["row_total"])
        self.assertEqual(result["totals"]["invoice_total"], order["financial"]["invoice_total"])
        self.assertEqual(result["totals"]["open_balance"], order["financial"]["due"])
        self.assertNotIn("billing_addr_raw", result)
        self.get(sales, endpoint, 403)
        self.assertEqual(self.client().get(endpoint).status_code, 303)
        other = self.post(self.owner, "/api/orders", {**body, "new_customer": {"name": "Other Buyer"}})
        other_id = self.get(self.owner, f"/api/order/{other['entity_id']}")["customer_id"]
        self.get(collector, f"/api/collections/accounts/{other_id}/invoices/{eid}", 404)
        with self.main.get_rw() as con:
            con.execute("UPDATE order_items SET price=NULL,row_total=NULL WHERE entity_id=? AND line_no=1", (eid,))
        missing = self.get(collector, endpoint)
        self.assertIsNone(missing["items"][0]["price"])
        self.assertIsNone(missing["items"][0]["row_total"])
        self.post(self.owner, f"/api/collections/{eid}", {"method": "cash", "amount": result["totals"]["open_balance"],
                                                       "request_key": "invoice-expansion-paid"})
        self.get(collector, endpoint, 404)

    def test_manual_account_payment_allocates_exact_selected_invoices(self):
        self.post(self.owner, "/api/staff/register", {"register_id": 1})
        body = {"items": [{"name": "Flowers", "price": "20"}], "delivery_charge": "0",
                "order_type": "Walk-In / Taken", "charge_to_house_account": True}
        first = self.post(self.owner, "/api/orders", {**body, "new_customer": {"name": "Selected buyer"}})
        customer = self.get(self.owner, f"/api/order/{first['entity_id']}")["customer_id"]
        second = self.post(self.owner, "/api/orders", {**body, "customer_id": customer})
        third = self.post(self.owner, "/api/orders", {**body, "customer_id": customer})
        other = self.post(self.owner, "/api/orders", {**body, "new_customer": {"name": "Unrelated buyer"}})
        endpoint = f"/api/collections/accounts/{customer}"
        a, b, c, d = [row["entity_id"] for row in (first, second, third, other)]
        def allocation(eid, cents):
            return {"entity_id": eid, "cents": cents}
        payment = {"method": "check", "amount": "15", "check_number": "12345",
                   "invoice_allocations": [allocation(b, 1000), allocation(c, 500)]}
        for bad in ([allocation(d, 1500)], [allocation(b, 1000), allocation(b, 500)],
                    [allocation(b, 1501)], [allocation(b, 2500)], []):
            self.post(self.owner, endpoint + "/quote", {**payment, "invoice_allocations": bad}, 409)
        self.post(self.owner, endpoint + "/quote", {**payment, "invoice_allocations": [allocation(b, -1)]}, 400)
        quote = self.post(self.owner, endpoint + "/quote", payment)
        self.assertTrue(quote["manual_allocation"])
        self.assertEqual([(row["entity_id"], row["cents"]) for row in quote["allocations"]], [(b, 1000), (c, 500)])
        pending = {**payment, "quote_hash": quote["quote_hash"], "request_key": "manual-apply-12345"}
        self.post(self.owner, endpoint, {**pending, "invoice_allocations": [allocation(a, 1500)]}, 409)
        saved = self.post(self.owner, endpoint, pending)
        self.assertTrue(saved["ok"])
        self.assertTrue(self.post(self.owner, endpoint, pending)["replayed"])
        self.post(self.owner, endpoint, {**pending, "invoice_allocations": [allocation(a,1500)]}, 409)
        balances = {r["entity_id"]: r["open_balance"] for r in self.get(self.owner, endpoint)["rows"]}
        self.assertEqual(balances, {a: 21.40, b: 11.40, c: 16.40})
        with self.main.get_db() as con:
            self.assertEqual([tuple(row) for row in con.execute("SELECT entity_id,cents,method FROM invoice_collections ORDER BY id")],
                             [(b, 1000, "check"), (c, 500, "check")])
        card = {"amount": "5", "method": "credit_card", "invoice_allocations": [allocation(c, 500)]}
        quote = self.post(self.owner, endpoint + "/quote", card)
        self.assertEqual(quote["allocations"][0]["entity_id"], c)
        card_request = {**card, "quote_hash": quote["quote_hash"], "request_key": "manual-card-12345"}
        with patch.object(self.main, "production_payment_guard", return_value=None):
            preflight = self.post(self.owner, endpoint + "/cardpointe/production/preflight", card_request)
            self.assertEqual(preflight["amount_cents"], quote["total_cents"])
            self.post(self.owner, endpoint + "/cardpointe/production/preflight",
                      {**card_request, "invoice_allocations": [allocation(a,500)]}, 409)
        self.post(self.owner, endpoint, card_request)
        self.assertEqual(self.get(self.owner, endpoint)["rows"][-1]["open_balance"], 11.40)

    def test_regular_staff_collects_account_payment_oldest_first_with_configured_fee(self):
        collector, _, _ = self.add_staff("account-collector", [(1, "sales"), (1, "collect")])
        sales, _, _ = self.add_staff("account-sales", [(1, "sales")])
        root = "/api/collections/accounts"
        body = {"items": [{"name": "Flowers", "price": "20"}], "delivery_charge": "0",
                "order_type": "Walk-In / Taken", "charge_to_house_account": True}
        first = self.post(self.owner, "/api/orders", {**body, "new_customer": {"name": "Account Buyer"}})
        customer_id = self.get(self.owner, f"/api/order/{first['entity_id']}")["customer_id"]
        second = self.post(self.owner, "/api/orders", {**body, "customer_id": customer_id})
        endpoint = f"{root}/{customer_id}"
        with self.main.get_rw() as con:
            self.main.receivables.save_late_fee_snapshot(con, "2026-11-12", {(f"customer:{customer_id}", "2026-11-10"): 250})
        account = self.get(collector, endpoint)
        self.assertEqual((account["open_balance"], account["payable_balance"], account["late_fees"]), (45.30, 42.80, 2.50))
        self.assertEqual([row["entity_id"] for row in account["rows"]], [first["entity_id"], second["entity_id"]])
        control = {"amount": "30", "method": "credit_card"}
        self.post(sales, endpoint + "/quote", control, 403)
        self.post(sales, endpoint, control, 403)
        self.post(collector, endpoint + "/quote", {"amount": "45.30", "method": "check"}, 409)
        initial = self.post(collector, endpoint + "/quote", control)
        self.assertEqual(initial["total_cents"], 3000)
        self.post(self.owner, "/api/location/settings", {"credit_card_fee_enabled": "1", "credit_card_fee_rate": "3.00",
                                                        "tax_rate": "10.00"})
        self.post(collector, endpoint, {**control, "quote_hash": initial["quote_hash"], "request_key": "account-stale-test"}, 409)
        for method in ("cash", "check", "debit_card"):
            no_fee = self.post(collector, endpoint + "/quote", {**control, "method": method})
            self.assertEqual((no_fee["fee_cents"], no_fee["fee_tax_cents"], no_fee["total_cents"]), (0, 0, 3000))
        quote = self.post(collector, endpoint + "/quote", control)
        self.assertEqual((quote["cents"], quote["fee_cents"], quote["fee_tax_cents"], quote["total_cents"]), (3000, 90, 6, 3096))
        self.assertEqual([(row["entity_id"], row["cents"]) for row in quote["allocations"]],
                         [(first["entity_id"], 2140), (second["entity_id"], 860)])
        pending = {**control, "quote_hash": quote["quote_hash"], "request_key": "account-confirm-test"}
        saved = self.post(collector, endpoint, pending)
        self.assertTrue(self.post(collector, endpoint, pending)["replayed"])
        self.post(collector, endpoint, {**pending, "method": "cash"}, 409)
        self.post(collector, endpoint, {**pending, "request_key": "account-stale-again"}, 409)
        account = self.get(collector, endpoint)
        self.assertEqual(account["open_balance"], 15.30)
        self.assertEqual([row["entity_id"] for row in account["rows"]], [second["entity_id"]])
        report = self.get(self.owner, "/api/collections")
        self.assertEqual((report["total_amount"], report["fee_amount"], report["fee_tax_amount"]), (30.96, .90, .06))
        tax_report = self.get(self.owner, "/api/reports/sales-tax")
        self.assertEqual(sum(row.get("collection_fee_tax", 0) for row in tax_report["rows"]), .06)
        self.post(self.owner, "/api/settings", {"receipt_mode": "network", "receipt_address": "192.168.1.30"})
        receipt = f"/api/collections/receipt/{saved['collection_id']}"
        with patch.object(self.main.receipt_printing, "send") as send:
            self.post(collector, receipt, {})
            self.assertTrue(self.post(collector, receipt, {})["already_sent"])
        send.assert_called_once()
        _, payload = send.call_args.args
        for line in (b"HOUSE-ACCOUNT PAYMENT", b"Credit-card fee", b"Tax on card fee", b"$30.96"):
            self.assertIn(line, payload)
        for order in (first, second):
            self.assertIn(f"Invoice {order['increment_id']}".encode(), payload)
        refund_path = f"/api/collections/{first['entity_id']}/adjustments"
        refundable = self.get(self.owner, refund_path)["refundable"][0]
        refund = {"kind": "refund", "amount": "21.40", "reason": "Card refund confirmed.",
                  "request_key": "account-refund-fee", "collection_id": refundable["id"]}
        self.post(self.owner, refund_path, refund, 409)
        self.post(self.owner, refund_path, {**refund, "expected_refund_cents": 2208})
        self.assertEqual(self.get(collector, endpoint)["open_balance"], 36.70)
        first_url = f"/api/order/{first['entity_id']}"
        self.post(self.owner, first_url + "/status", {"status": "Cancelled"})
        self.assertEqual(self.get(collector, endpoint)["open_balance"], 15.30)
        preserved = self.get(self.owner, "/api/collections")
        self.assertEqual(preserved["total_amount"], 8.88)
        self.assertCountEqual([row["activity"] for row in preserved["rows"]],
                              ["Account collection", "Account collection", "Account refund"])
        with patch.object(self.main.receipt_printing, "send") as send:
            self.assertTrue(self.post(collector, receipt, {})["already_sent"])
            send.assert_not_called()
        self.assertTrue(self.get(self.owner, first_url)["can_delete"])
        self.post(self.owner, first_url + "/status", {"status": "In Progress"})
        payment = {"method": "check", "amount": "34.20"}
        due = self.post(collector, endpoint + "/quote", payment)
        final = self.post(collector, endpoint, {**payment, "quote_hash": due["quote_hash"],
                                               "request_key": "account-check-payment"})
        self.assertEqual((final["total_cents"], final["balance_cents"]), (3420, 250))
        from app.terminal_print_queue import COOKIE as print_cookie
        printer_setup = "/api/settings/terminal-printers"
        printer_api = "/api/terminal-print"
        terminal = self.post(self.owner, printer_setup, {"name": "Collections"})["terminal_id"]
        code = self.post(self.owner, printer_api + f"/setup/{terminal}", {"action": "pair"})["code"]
        device = self.client()
        token = self.post(device, printer_api + "/device/pair", {"code": code})["token"]
        headers = {"Authorization": "Bearer " + token}
        inventory = {"printers": ["Office"]}
        self.assertEqual(device.post(printer_api + "/device/poll", headers=headers, json=inventory).status_code, 200)
        self.assertEqual(self.owner.put(printer_setup + "/" + terminal,
                         json={"mode": "configured", "printers": {"receipt": "Office"}}).status_code, 200)
        collector.cookies.set(print_cookie, self.owner.cookies.get(print_cookie), path=printer_api)
        request = {"collection": final["collection_id"], "key": "paid-account-print"}
        self.post(self.owner, printer_api + "/jobs", request, 404)
        job = self.post(collector, printer_api + "/jobs", request)
        self.post(collector, f"/api/collections/receipt/{final['collection_id']}", {}, 409)
        claimed = device.post(printer_api + "/device/poll", headers=headers, json=inventory).json()["job"]
        self.assertEqual(claimed["id"], job["id"])
        self.assertIn("$34.20", claimed["html"])
        self.assertEqual(device.post(printer_api + "/device/result", headers=headers,
                         json={"id": job["id"], "state": "sent"}).status_code, 200)
        self.assertTrue(self.post(collector, f"/api/collections/receipt/{final['collection_id']}", {})["already_sent"])

        self.assertEqual(self.get(collector, endpoint)["rows"], [])

    def test_relay_provider_presets_and_credentials_follow_the_saved_account(self):
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            secret = Path(directory) / "smtp-password"
            with patch.object(self.main, "SMTP_PASSWORD_FILE", secret):
                gmail = {"smtp_enabled": "1", "smtp_host": "smtp.gmail.com", "smtp_port": 587,
                         "smtp_security": "starttls", "smtp_username": "shop@example.test",
                         "smtp_from_address": "shop@example.test"}
                self.post(self.owner, "/api/settings", gmail)
                secret.write_text("existing app password")
                self.assertTrue(self.get(self.owner, "/api/settings"))
                yahoo = {"smtp_host": "smtp.mail.yahoo.com", "smtp_port": 465,
                         "smtp_security": "SSL", "smtp_username": "shop@yahoo.example",
                         "smtp_from_address": "shop@yahoo.example"}
                self.post(self.owner, "/api/settings", yahoo)
                rows = {row["key"]: row for row in self.get(self.owner, "/api/settings")}
                self.assertEqual(rows["smtp_security"]["value"], "tls")
                self.assertEqual(rows["smtp_security"]["standard_ports"], {"starttls": "587", "tls": "465"})
                self.assertEqual({key: value["host"] for key, value in rows["smtp_host"]["presets"].items()}, {
                    "gmail": "smtp.gmail.com", "yahoo": "smtp.mail.yahoo.com",
                    "aol": "smtp.aol.com", "icloud": "smtp.mail.me.com"})
                self.assertEqual(rows["smtp_password_configured"]["value"], "0")
                with patch.object(self.main.smtp_relay.smtplib, "SMTP_SSL") as connect:
                    self.post(self.owner, "/api/settings/smtp-test", {}, 400)
                    connect.assert_not_called()
                self.post(self.owner, "/api/settings/smtp-password",
                          {"identity": ["smtp.gmail.com", gmail["smtp_username"]], "password": "wrong account"}, 409)
                self.post(self.owner, "/api/settings", gmail)
                with patch.object(self.main.smtp_relay, "test_connection") as test_connection:
                    self.post(self.owner, "/api/settings/smtp-test", {})
                    self.assertEqual(test_connection.call_args.args[1], "existing app password")

                self.post(self.owner, "/api/settings", yahoo)
                self.post(self.owner, "/api/settings/smtp-password", {
                    "identity": [yahoo["smtp_host"], yahoo["smtp_username"]], "password": "new app password"})
                with patch.object(self.main.smtp_relay, "test_connection") as test_connection:
                    self.post(self.owner, "/api/settings/smtp-test", {})
                    settings, password = test_connection.call_args.args
                    self.assertEqual((settings["smtp_host"], settings["smtp_security"], password),
                                     ("smtp.mail.yahoo.com", "tls", "new app password"))
                self.post(self.owner, "/api/settings", gmail)
                self.post(self.owner, "/api/settings/smtp-test", {}, 400)

    def test_house_accounts_due_reflects_saved_profile_contacts_on_next_read(self):
        self.post(self.owner, "/api/settings", {"smtp_enabled": "1", "smtp_host": "smtp.example.test",
                  "smtp_from_address": "shop@example.test"})
        order = self.post(self.owner, "/api/orders", {
            "items": [{"name": "Flowers", "price": "20"}], "delivery_charge": "0",
            "order_type": "Walk-In / Taken", "charge_to_house_account": True,
            "new_customer": {"name": "Updated Contact Buyer", "phone": "8035550102"},
        })
        cid = self.get(self.owner, f"/api/order/{order['entity_id']}")["customer_id"]
        profile_url = f"/api/customer/{cid}/profile"
        due_url = "/api/reports/accounts-receivable?view=open"
        before = self.get(self.owner, due_url)["rows"][0]
        self.assertIsNone(before["email"])
        self.assertEqual(before["phone"], "8035550102")
        self.assertIn("Missing", before["statement_email_issue"])

        profile = self.get(self.owner, profile_url)
        self.post(self.owner, profile_url, {"expected_revision": profile["record_revision"],
                  "fields": {"email": "updated@example.test", "phone": "8035550103"}})
        after = self.get(self.owner, due_url)["rows"][0]
        self.assertEqual(after["account_key"], before["account_key"])
        self.assertEqual(after["open_balance"], before["open_balance"])
        self.assertEqual((after["email"], after["phone"]), ("updated@example.test", "8035550103"))
        self.assertIsNone(after["statement_email_issue"])
        self.assertEqual(self.get(self.owner, due_url + "&q=updated%40example.test")["rows"], [after])

    def enable_payment_receipts(self):
        self.post(self.owner, "/api/settings", {"smtp_enabled": "1", "smtp_host": "smtp.example.test",
                  "smtp_from_address": "shop@example.test", "auto_email_receipts": True})

    def queued_receipts(self):
        from email import policy
        from email.parser import BytesParser
        with self.main.get_db() as db:
            return [BytesParser(policy=policy.default).parsebytes(row["message"]) for row in db.execute(
                "SELECT message FROM smtp_email_queue WHERE state='queued' ORDER BY id")]

    def test_automatic_payment_receipt_is_opt_in_and_sends_once_to_buyer_after_commit(self):
        def toggle():
            return next(row for row in self.get(self.owner, "/api/settings") if row["key"] == "auto_email_receipts")

        self.assertEqual(toggle()["value"], "0")
        cashier, _, _ = self.add_staff("receipt-counter", [(1, "sales")])
        self.post(cashier, "/api/settings", {"auto_email_receipts": "1"}, 403)
        self.post(self.owner, "/api/settings", {"auto_email_receipts": "maybe"}, 400)
        self.post(self.owner, "/api/settings", {"auto_email_receipts": True}, 400)
        self.post(cashier, "/api/staff/register", {"register_id": 1})
        sale = {"items": [{"name": "Flowers", "price": "30"}], "delivery_charge": "0",
                "payment": {"method": "cash", "amount": "10.50", "note": "Private note"},
                "customer_email": "buyer@example.test", "recipient_email": "gift@example.test"}
        self.post(cashier, "/api/orders", sale)
        self.enable_payment_receipts()
        self.assertEqual(toggle()["value"], "1")
        for missing in ("", "bad", "old@placeholder.example.invalid"):
            self.post(cashier, "/api/orders", {**sale, "customer_email": missing})
        self.assertEqual(self.queued_receipts(), [])
        with patch.object(self.main.smtp_relay, "connected") as connect:
            sale["request_key"] = "checkout-receipt-replay"
            order = self.post(cashier, "/api/orders", sale)
            self.post(cashier, "/api/orders", sale)
            connect.assert_not_called()
            self.assertEqual(len(self.queued_receipts()), 1)
            self.main.statement_email.dispatch(self.main)
            self.main.statement_email.dispatch(self.main)
            send = connect.return_value.__enter__.return_value.send_message
            send.assert_called_once()
            message = send.call_args.args[0]
            self.assertEqual(message["To"], "buyer@example.test")
            body = message.get_body(("plain",)).get_content()
            self.assertIn(f"Order #{order['increment_id']}", body)
            self.assertIn("$10.50", body)
            self.assertNotIn("Private note", body)
            self.assertNotIn("gift@example.test", body)
            self.assertTrue(next(message.iter_attachments()).get_payload(decode=True).startswith(b"%PDF"))
        self.post(self.owner, "/api/settings", {"auto_email_receipts": False})
        sale.pop("request_key")
        self.post(cashier, "/api/orders", sale)
        self.assertEqual(self.queued_receipts(), [])

    def test_payment_receipt_follows_checkout_rollback_and_includes_store_credit(self):
        self.enable_payment_receipts()
        sale = {"items": [{"name": "Roses", "price": "10"}], "delivery_charge": "0",
                "new_customer": {"name": "Credit Buyer", "email": "buyer@example.test"},
                "payment": {"method": "cash", "amount": "50"}, "allow_store_credit": True,
                "store_credit_cents": 3930, "request_key": "receipt-rollback-test"}
        with patch.object(self.main.inventory_reservations, "consume_pos_sale", side_effect=ValueError("Sold out")):
            self.post(self.owner, "/api/orders", sale, 409)
        self.assertEqual(self.queued_receipts(), [])
        self.post(self.owner, "/api/orders", sale)
        receipt, = self.queued_receipts()
        body = receipt.get_body(("plain",)).get_content()
        self.assertIn("Amount received | $50.00", body)
        self.assertIn("Applied to balance | $10.70", body)
        self.assertIn("Issued as store credit | $39.30", body)

    def test_one_receipt_per_collection_even_when_payment_covers_two_invoices(self):
        self.enable_payment_receipts()
        charge = {"items": [{"name": "Arrangement", "price": "20"}], "delivery_charge": "0",
                  "order_type": "Walk-In / Taken", "charge_to_house_account": True}
        first = self.post(self.owner, "/api/orders", {**charge, "new_customer": {
            "name": "Account Buyer", "email": "account@example.test"}})
        eid = first["entity_id"]
        cid = self.get(self.owner, f"/api/order/{eid}")["customer_id"]
        second = self.post(self.owner, "/api/orders", {**charge, "customer_id": cid})
        self.assertEqual(self.queued_receipts(), [])
        partial = {"method": "cash", "amount": "5", "request_key": "partial-receipt-test"}
        for _ in range(2):
            self.post(self.owner, f"/api/collections/{eid}", partial)
        target = f"/api/collections/accounts/{cid}"
        self.post(self.owner, "/api/location/settings", {"credit_card_fee_enabled": "1", "credit_card_fee_rate": "3"})
        payment = {"method": "credit_card", "amount": "30", "request_key": "multi-receipt-test"}
        quote = self.post(self.owner, target + "/quote", payment)
        for _ in range(2):
            self.post(self.owner, target, {**payment, "quote_hash": quote["quote_hash"]})
        single, multiple = self.queued_receipts()
        self.assertEqual(single["To"], "account@example.test")
        self.assertIn("$5.00", single.get_body(("plain",)).get_content())
        self.assertEqual(multiple["To"], "account@example.test")
        body = multiple.get_body(("plain",)).get_content()
        for order in (first, second):
            self.assertIn(f"Invoice #{order['increment_id']}", body)
        self.assertIn("Amount received | $30.96", body)
        self.assertIn("Credit card fee | $0.90", body)
        self.assertIn("Tax on card fee | $0.06", body)
        self.assertIn("$16.40", body)
        self.assertIn("$13.60", body)

    def test_ticket_receipt_only_when_payment_received_and_queue_failure_does_not_lose_payment(self):
        self.enable_payment_receipts()
        sale = {"items": [{"name": "Flowers", "price": "10"}], "delivery_charge": "0",
                "new_customer": {"name": "Ticket Buyer", "email": "buyer@example.test"}, "payment_method": "cash"}
        eid = self.post(self.owner, "/api/orders", sale)["entity_id"]
        path = f"/api/order/{eid}/payment-type"
        self.assertEqual(self.queued_receipts(), [])
        for method, received in (("cash", True), ("check", False)):
            view = self.get(self.owner, path)
            self.post(self.owner, path, {"digest": view["digest"], "reason": "Counter sale",
                                        "method": method, "mark_paid": received})
        receipt, = self.queued_receipts()
        self.assertEqual(receipt["To"], "buyer@example.test")
        self.assertIn("$10.70", receipt.get_body(("plain",)).get_content())
        with patch.object(self.main.statement_email, "enqueue", side_effect=RuntimeError("Queue unavailable")):
            with self.assertLogs(self.main.payment_receipts.LOG, level="WARNING"):
                paid = self.post(self.owner, "/api/orders", {**sale, "payment": {"method": "cash", "amount": 10}})
        self.assertEqual(self.get(self.owner, f"/api/order/{paid['entity_id']}")["payments"][0]["amount"], 10)
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM statement_email_requests").fetchone()[0], 1)

    def test_proposal_receipt_excludes_backdated_entries_and_retries(self):
        self.enable_payment_receipts()
        pid = self.post(self.owner, "/api/proposals", {"type": "event", "title": "Dinner",
            "new_customer": {"name": "Event Buyer", "email": "event@example.test"},
            "deposit": {"kind": "deposit", "amount": "100", "apply_to_total": False}})["entity_id"]
        path = f"/api/proposal/{pid}/payments"
        deposit = {"kind": "deposit", "amount": "30", "method": "check", "request_id": "today-deposit"}
        self.post(self.owner, path, {**deposit, "paid_on": "2018-11-10", "request_id": "older-deposit"})
        self.post(self.owner, path, deposit)
        self.post(self.owner, path, deposit)
        receipt, = self.queued_receipts()
        self.assertEqual(receipt["To"], "event@example.test")
        self.assertIn(f"Proposal #{pid}", receipt.get_body(("plain",)).get_content())

    def test_statement_email_previews_verified_balances_and_sends_each_account_once(self):
        from contextlib import nullcontext
        import smtplib
        from unittest.mock import Mock

        preview_path = "/api/receivables/email/preview"
        send_path = "/api/receivables/email/send"
        report = "/api/reports/accounts-receivable"
        cashier, _, _ = self.add_staff("email-counter", [(1,"sales")])
        self.assertFalse(self.get(self.owner, report)["statement_email_available"])
        self.post(self.owner, preview_path, {}, 400)
        self.post(cashier, preview_path, {}, 403)
        self.post(cashier, send_path, {}, 403)
        self.post(self.owner, "/api/settings", {"smtp_enabled":"1", "smtp_host":"smtp.example.test",
                  "smtp_from_address":"shop@example.test", "smtp_reply_to":"reply@example.test"})
        self.assertTrue(self.get(self.owner, report)["statement_email_available"])
        body = {"items":[{"name":"Flowers","price":"20"}], "delivery_charge":"0",
                "order_type":"Walk-In / Taken", "charge_to_house_account":True}
        for name, address in (("First Buyer","first@example.test"), ("Second Buyer","second@example.test"),
                              ("Missing Email",""), ("Shared Mailbox","shared@example.test"),
                              ("Imported Fake Email","fixture@placeholder.example.invalid")):
            self.post(self.owner, "/api/orders", {**body,"new_customer":{"name":name,"email":address}})
        self.post(self.owner, "/api/orders", {**body,"charge_to_house_account":False,"payment_method":"cash",
                  "new_customer":{"name":"Other Profile","email":"shared@example.test"}})
        accounts = {row["name"]:row for row in self.get(self.owner, report)["rows"]}
        self.assertIsNone(accounts["First Buyer"]["statement_email_issue"])
        self.assertIsNone(accounts["Shared Mailbox"]["statement_email_issue"])
        self.assertIn("Missing", accounts["Imported Fake Email"]["statement_email_issue"])
        filtered = self.get(self.owner, report + "?view=open&q=FIRST%40EXAMPLE.TEST")
        self.assertEqual([row["name"] for row in filtered["rows"]], ["First Buyer"])
        self.assertEqual((filtered["total"], filtered["open_accounts"]), (1, 5))
        # An imported value written after startup is still ineligible immediately.
        fake = "  fixture@Placeholder.Example.Invalid "
        with sqlite3.connect(self.main.DB) as db:
            self.assertIsNone(db.execute("SELECT email FROM customers WHERE name='Imported Fake Email'").fetchone()[0])
            db.execute("UPDATE customers SET email=? WHERE name='Imported Fake Email'", (fake,))
        relay = Mock()
        relay.send_message.side_effect = [None, smtplib.SMTPRecipientsRefused({}), None]
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)) as connect:
            self.post(self.owner, preview_path, {}, 400)
            preview = self.post(self.owner, preview_path, {"all_open":True})
            self.assertEqual(len(preview["rows"]), 5)
            by_name = {row["name"]:row for row in preview["rows"]}
            first, second = (by_name[name]["account_key"] for name in ("First Buyer","Second Buyer"))
            self.assertEqual(by_name["First Buyer"]["open_balance"], 21.4)
            self.assertIn("Missing", by_name["Missing Email"]["reason"])
            self.assertIsNone(by_name["Imported Fake Email"]["email"])
            shared = by_name["Shared Mailbox"]["account_key"]
            self.assertIsNone(by_name["Shared Mailbox"]["reason"])
            self.assertIsNone(self.get(self.owner, "/api/customer-account?key=" + shared)["statement_email_issue"])
            shared_preview = self.post(self.owner, preview_path, {"account_keys": [shared]})["rows"][0]
            self.assertIsNone(shared_preview["reason"])
            self.assertEqual(shared_preview["email"], "shared@example.test")
            selection = {"account_keys": [first]}
            single = self.post(self.owner, preview_path, selection)
            self.assertEqual(single["rows"], [{**by_name["First Buyer"], "account_email": "first@example.test",
                                               "recipient_editable": True}])
            override = {"recipient_email": "billing@example.test"}
            self.post(self.owner, preview_path, {"all_open": True, **override}, 400)
            self.post(self.owner, preview_path, {"account_keys": [first, second], **override}, 400)
            self.post(self.owner, preview_path, {**selection, "recipient_email": "sales@example.test\nCc: other@example.test"}, 400)
            changed = self.post(self.owner, preview_path, {**selection, **override})
            self.assertEqual(changed["rows"][0]["email"], "billing@example.test")
            self.assertNotEqual(changed["digest"], single["digest"])
            missing = by_name["Missing Email"]["account_key"]
            self.assertEqual(self.post(self.owner, preview_path, {"account_keys": [missing], **override})["rows"][0]["reason"], None)
            self.post(self.owner, send_path, {**selection, **override, "digest": single["digest"],
                                              "request_key": "c" * 32}, 409)
            connect.assert_not_called()
            self.post(self.owner, send_path, {"all_open":True, "digest":"invalid", "request_key":"a"*32}, 409)
            connect.assert_not_called()
            payload = {"all_open":True, "digest":preview["digest"], "request_key":"b"*32}
            result = self.post(self.owner, send_path, payload)
            self.assertEqual(result, {"sent":[first, shared],"failed":[second],"uncertain":[], "not_attempted":[], "queued":[],
                                      "skipped":[row["account_key"] for row in preview["rows"] if row["reason"]]})
            self.assertEqual(self.post(self.owner, send_path, payload), result)
            self.assertEqual(relay.send_message.call_count, 3)
            sent = relay.send_message.call_args_list[0].args[0]
            self.assertEqual(str(sent["To"]), "first@example.test")
            self.assertEqual(str(sent["Reply-To"]), "reply@example.test")
            self.assertIn("Total amount due", sent.get_body(preferencelist=("plain",)).get_content())
            self.assertIn("$21.40", sent.get_body(preferencelist=("plain",)).get_content())
            self.assertIn("due ", sent.get_body(preferencelist=("plain",)).get_content())
            self.assertNotIn("Second Buyer", sent.get_body(preferencelist=("plain",)).get_content())

    def test_customer_documents_email_ledger_and_only_confirmed_paid_invoices(self):
        from contextlib import nullcontext
        from unittest.mock import Mock

        preview_path = "/api/receivables/email/preview"
        send_path = "/api/receivables/email/send"
        self.post(self.owner, "/api/settings", {"smtp_enabled": "1", "smtp_host": "smtp.example.test",
                  "smtp_from_address": "shop@example.test"})
        cashier, _, _ = self.add_staff("document-cashier", [(1, "sales")])
        order = {"items": [{"name": "Flowers <with vase>", "price": "20"}], "delivery_charge": "0",
                 "order_type": "Walk-In / Taken", "charge_to_house_account": True}
        first = self.post(self.owner, "/api/orders", {**order,
                          "new_customer": {"name": "Ledger Buyer", "email": "buyer@example.test"}})
        eid = first["entity_id"]
        cid = self.get(self.owner, f"/api/order/{eid}")["customer_id"]
        key = f"customer:{cid}"
        detail_url = "/api/customer-account?key=" + key
        ledger = {"document": "ledger", "account_key": key}
        paid = {"document": "paid_invoice", "account_key": key, "invoice_id": eid}
        self.post(cashier, preview_path, ledger, 403)
        self.post(cashier, send_path, ledger, 403)
        self.post(self.owner, preview_path, paid, 400)
        initial = self.post(self.owner, preview_path, ledger)
        self.assertEqual(initial["rows"][0]["open_balance"], 21.40)

        self.post(self.owner, "/api/admin/registers", {"name": "Ledger register", "settings": {}})
        for amount, request_key in (("10", "ledger-test-first-payment"), ("11.40", "ledger-test-final-payment")):
            self.post(self.owner, f"/api/collections/{eid}",
                      {"amount": amount, "method": "check", "request_key": request_key})
        with self.main.get_rw() as db:
            db.execute("UPDATE invoice_collections SET collected_at='2026-11-11T02:40:00+00:00' WHERE entity_id=?",
                       (eid,))
            db.execute("UPDATE invoice_collections SET collected_at='2026-11-09T02:40:00+00:00' WHERE request_key=?",
                       ("ledger-test-first-payment",))
        detail = self.get(self.owner, detail_url)
        self.assertTrue(detail["account_email_available"])
        self.assertFalse(detail["statement_email_available"])
        self.assertEqual(detail["history"]["rows"][0]["paid_invoice"]["paid_on"], "2026-11-10")

        other = self.post(self.owner, "/api/orders", {**order,
                          "new_customer": {"name": "Other Account", "email": "other@example.test"}})
        other_cid = self.get(self.owner, f"/api/order/{other['entity_id']}")["customer_id"]
        self.post(self.owner, preview_path, {**paid, "account_key": f"customer:{other_cid}"}, 400)
        relay = Mock()
        with patch.object(self.main.smtp_relay, "connected", return_value=nullcontext(relay)) as connect:
            self.post(self.owner, send_path, {**ledger, "digest": initial["digest"], "request_key": "1" * 32}, 409)
            ledger_preview = self.post(self.owner, preview_path, ledger)
            paid_to = {**paid, "recipient_email": "billing@example.test"}
            paid_preview = self.post(self.owner, preview_path, paid_to)
            self.assertEqual(ledger_preview["rows"][0]["open_balance"], 0)
            self.assertEqual(paid_preview["rows"][0]["paid_on"], "2026-11-10")
            connect.assert_not_called()
            ledger_send = {**ledger, "digest": ledger_preview["digest"], "request_key": "2" * 32}
            result = self.post(self.owner, send_path, ledger_send)
            self.assertEqual(result["sent"], [key])
            self.assertEqual(self.post(self.owner, send_path, ledger_send), result)
            self.assertEqual(paid_preview["rows"][0]["account_email"], "buyer@example.test")
            self.assertEqual(self.post(self.owner, send_path, {**paid_to, "digest": paid_preview["digest"],
                                  "request_key": "3" * 32})["sent"], [key])
        self.assertEqual(relay.send_message.call_count, 2)
        ledger_mail, invoice_mail = [call.args[0] for call in relay.send_message.call_args_list]
        self.assertEqual(str(ledger_mail["To"]), "buyer@example.test")
        self.assertEqual(str(invoice_mail["To"]), "billing@example.test")
        self.assertEqual(self.get(self.owner, detail_url)["email"], "buyer@example.test")
        self.assertIn("Current verified house-account balance: $0.00", ledger_mail.get_body(preferencelist=("plain",)).get_content())
        self.assertIn("2026-11-08 | 501 | Payment (Check)", ledger_mail.get_body(preferencelist=("plain",)).get_content())
        self.assertIn("2026-11-10 | 501 | Payment (Check)", ledger_mail.get_body(preferencelist=("plain",)).get_content())
        self.assertNotIn("Other Account", ledger_mail.get_body(preferencelist=("plain",)).get_content())
        pdf = next(invoice_mail.iter_attachments())
        self.assertEqual(pdf.get_content_type(), "application/pdf")
        self.assertTrue(pdf.get_content().startswith(b"%PDF-"))
        invoice = invoice_mail.get_body(preferencelist=("html",)).get_content()
        self.assertIn("Paid on", invoice)
        self.assertIn("2026-11-10", invoice)
        self.assertIn("Flowers &lt;with vase&gt;", invoice)
        self.assertNotIn("onclick", invoice)

        order_path = f"/api/order/{eid}"
        self.assertEqual(self.get(self.owner, order_path)["receipt_email"], "buyer@example.test")
        self.post(self.owner, order_path + "/email-receipt", {"recipient_email": "invalid"}, 400)
        self.assertTrue(self.post(self.owner, order_path + "/email-receipt",
                                  {"recipient_email": "billing@example.test"})["pending_send"])
        with sqlite3.connect(self.main.DB) as db:
            self.assertEqual(db.execute("SELECT new FROM audit_log WHERE tbl='orders' AND row_id=? "
                                        "AND field='email_receipt_recipient'", (str(eid),)).fetchone()[0],
                             "billing@example.test")

    def test_archived_invoice_with_no_dated_payment_proof_has_no_paid_on_date(self):
        self.post(self.owner, "/api/settings", {"smtp_enabled": "1", "smtp_host": "smtp.example.test",
                  "smtp_from_address": "shop@example.test"})
        order = self.post(self.owner, "/api/orders", {
            "items": [{"name": "Flowers", "price": "20"}], "delivery_charge": "0",
            "order_type": "Walk-In / Taken", "payment": {"method": "cash", "amount": "21.40"},
            "new_customer": {"name": "Archive Buyer", "email": "archive@example.test"},
        })
        eid = order["entity_id"]
        cid = self.get(self.owner, f"/api/order/{eid}")["customer_id"]
        key = f"customer:{cid}"
        current = self.get(self.owner, "/api/customer-account?key=" + key)["history"]["rows"][0]
        self.assertIsNotNone(current["paid_invoice"]["paid_on"])
        with self.main.get_rw() as db:
            db.execute("UPDATE orders SET source='archive' WHERE entity_id=?", (eid,))
            db.execute("UPDATE payments SET source='archive' WHERE entity_id=?", (eid,))
        preview = self.post(self.owner, "/api/receivables/email/preview",
                            {"document": "paid_invoice", "account_key": key, "invoice_id": eid})
        self.assertIsNone(preview["rows"][0]["paid_on"])
        self.assertEqual(preview["rows"][0]["invoice_reference"], order["increment_id"])

    def test_legacy_placeholder_cleanup_preserves_customer_links_and_genuine_emails(self):
        fake = "  fixture@PLACEHOLDER.EXAMPLE.INVALID "
        real = "buyer@placeholder.example.invalid.example"
        with sqlite3.connect(self.main.DB) as db:
            db.executemany("INSERT INTO customers(customer_id,name,email) VALUES(?,?,?)",
                           [(200, "Imported buyer", fake), (201, "Other buyer", real)])
            db.execute("UPDATE orders SET customer_id=200,customer_email=?,sender_email=?,recipient_email=? WHERE entity_id=1",
                       (fake, fake, real))
            db.execute("INSERT INTO orders(entity_id,increment_id,guest_email_key) VALUES(900,'900',?)", (fake,))
            db.execute("INSERT INTO search(rowid,email) VALUES(1,?)", (fake,))
        self.main.initialize_locations.cache_clear()
        self.get(self.owner, "/api/staff/session")
        with sqlite3.connect(self.main.DB) as db:
            self.assertEqual(db.execute("SELECT email FROM customers WHERE customer_id IN (200,201) ORDER BY customer_id").fetchall(),
                             [(None,), (real,)])
            self.assertEqual(db.execute("SELECT customer_id,customer_email,sender_email,recipient_email FROM orders WHERE entity_id=1").fetchone(),
                             (200, None, None, real))
            self.assertIsNone(db.execute("SELECT guest_email_key FROM orders WHERE entity_id=900").fetchone()[0])
            self.assertIsNone(db.execute("SELECT email FROM search WHERE rowid=1").fetchone()[0])

    def test_validate_address_on_snapshot_schema_and_clear_badge_after_correction(self):
        route = "/api/order/1/validate-address"
        with sqlite3.connect(self.main.DB) as db:
            db.execute("UPDATE orders SET order_type='Phone / Delivery', shipping_addr_raw=? WHERE entity_id=1",
                       ("55 Fixture Ave & Suite 2, Example, SC 29115",))
        cashier, _, _ = self.add_staff("validation-cashier", [(1,"sales")])
        self.post(cashier, route, {}, 403)
        self.assertTrue(self.post(self.owner, route, {})["validated"])
        self.assertEqual(self.get(self.owner, "/api/order/1")["address_validated"], 1)
        self.post(self.owner, "/api/order/1/correct", {"field":"shipping_addr_raw","value":"Example, SC 29115"})
        self.assertEqual(self.get(self.owner, "/api/order/1")["address_validated"], 0)
        self.assertFalse(self.post(self.owner, route, {})["validated"])
        with sqlite3.connect(self.main.DB) as db:
            db.execute("UPDATE orders SET order_type='Phone / Pickup', shipping_addr_raw=NULL, billing_addr_raw=? WHERE entity_id=1",
                       ("55 Fixture Ave\nExample, SC 29115",))
        self.assertTrue(self.post(self.owner, route, {})["validated"])

    def test_admin_can_edit_imported_saved_venue(self):
        with sqlite3.connect(self.main.DB) as db:
            db.execute("""INSERT INTO shortcut_addresses(entity_id,company,street,city,postcode,full_address,status)
                          VALUES(55,'Old Chapel','5 Main Street','Example','29115','5 Main Street, Example, SC 29115',1)""")
        cashier, _, _ = self.add_staff("venue-cashier", [(1,"sales")])
        route = "/api/settings/address-shortcuts/55"
        body = {"company":"New Chapel","street":"8 Main Street","city":"Example","region":"SC",
                "postcode":"29115","country":"US","telephone":"803-555-0100"}
        self.assertEqual(cashier.put(route, json=body).status_code, 403)
        self.assertEqual(self.owner.put(route, json={**body,"street":""}).status_code, 400)
        updated = self.owner.put(route, json=body)
        self.assertEqual(updated.status_code, 200)
        rows = self.get(cashier, "/api/shortcuts")["addresses"]
        self.assertEqual(rows, [updated.json()["shortcut"]])
        self.assertEqual(rows[0]["full_address"], "8 Main Street, Example, SC 29115, US")
        with sqlite3.connect(self.main.DB) as db:
            self.assertEqual(db.execute("SELECT source FROM shortcut_addresses WHERE entity_id=55").fetchone()[0], "clone")

    def test_application_credits_render_on_web_pages_only(self):
        anonymous = self.client()
        for client, route in ((anonymous, "/login"), (anonymous, "/delivery-log"), (self.owner, "/")):
            with self.subTest(route=route):
                response = client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text.count('<footer class="site-credits"'), 1)
                self.assertIn("Strata Development Platform", response.text)
                self.assertIn('href="https://www.stratadevplatform.com"', response.text)
                self.assertIn('in conjunction with <strong>The Garden Gate Florist</strong>', response.text)
                self.assertIn('href="https://www.thegardengateflowershop.com"', response.text)
                self.assertIn('href="/static/credits-footer.css"', response.text)
                self.assertNotIn("<!-- site-credits -->", response.text)
        stylesheet = anonymous.get("/static/credits-footer.css")
        self.assertEqual(stylesheet.status_code, 200)
        self.assertIn("@media print { .site-credits { display: none !important; } }", stylesheet.text)
        self.assertNotIn("site-credits", self.owner.get("/print/1/invoice").text)

    def test_driver_code_length_and_sign_in(self):
        _, driver_id, _ = self.add_staff("short-code-driver", [(1, "driver")])
        route = f"/api/admin/delivery-log/codes/{driver_id}"
        login = "/delivery-log/api/session"
        phone = self.client()
        for code in ("123", "ab-c", "x" * 33):
            self.assertEqual(self.owner.put(route, json={"code": code}).status_code, 400)
        for code in ("0042", "Rose", "A2b3", "x" * 32):
            with self.subTest(code=code):
                self.assertEqual(self.owner.put(route, json={"code": code}).status_code, 200)
                self.assertEqual(phone.post(login, json={"code": code.lower()}).status_code, 200)
                self.get(phone, "/delivery-log/api/stops")
                if code == "0042":
                    self.assertEqual(self.client().post(login, json={"code": "42"}).status_code, 401)

    def test_mobile_delivery_log_separates_driver_sessions_and_saves_proof(self):
        import base64
        from io import BytesIO
        from PIL import Image

        driver, driver_id, _ = self.add_staff("mobile-driver", [(1, "driver")])
        _, other_id, _ = self.add_staff("other-driver", [(1, "driver")])
        phone = self.client()
        root = "/delivery-log/api"
        admin = "/api/admin/delivery-log"
        self.assertEqual(phone.get("/delivery-log").status_code, 200)
        self.assertEqual(phone.get("/delivery-log/manifest.webmanifest").json()["display"], "standalone")
        self.get(phone, root + "/stops", 401)
        self.get(driver, root + "/stops", 401)
        self.get(driver, admin, 403)
        code_route = f"{admin}/codes/{driver_id}"
        self.assertEqual(driver.put(code_route, json={"code": "DriverCode1"}).status_code, 403)
        self.assertEqual(self.owner.put(code_route, json={"code": "123"}).status_code, 400)
        self.assertEqual(self.owner.put(code_route, json={"code": "DriverCode1"}).status_code, 200)
        self.assertEqual(self.owner.put(f"{admin}/codes/{other_id}", json={"code": "drivercode1"}).status_code, 409)
        with self.main.get_rw() as con:
            con.execute("""UPDATE orders SET shipping_name='Taylor Example',
                shipping_addr_raw='55 Venue Avenue,Example,SC,29115',delivery_date='2026-11-13',
                sender_text='Sender\n803-555-0101',recipient_text='Taylor Example\nFax: 803-555-0102',
                order_type='Phone / Delivery',estimated_round_trip_miles=11.5 WHERE entity_id=1""")
            con.execute("INSERT INTO orders(entity_id,increment_id,detail_status,shipping_addr_raw,order_type)"
                        " VALUES (2,'501','Ready for Delivery','Other address','Phone / Delivery')")
        for eid, did in ((1, driver_id), (2, other_id)):
            self.post(self.owner, f"/api/dispatch/{eid}/driver", {"driver_id": did})
        response = phone.post(root + "/session", json={"code": "drivercode1"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])
        self.assertIn("Path=/delivery-log", response.headers["set-cookie"])
        self.assertEqual(phone.get("/api/orders").status_code, 303)
        schedule = root + "/stops?date=2026-11-13"
        stops = self.get(phone, schedule)["rows"]
        self.assertEqual([row["entity_id"] for row in stops], [1])
        self.assertEqual(stops[0]["address"], "55 Venue Avenue\nExample, SC 29115")
        self.assertNotIn("customer_email", stops[0])
        self.assertIsNone(stops[0]["recipient_phone"])
        with self.main.get_rw() as con:
            con.execute("""UPDATE orders SET recipient_text='Taylor Example\nMobile: (803) 555-0103 ext. 42'
                           WHERE entity_id=1""")
        updated = self.get(phone, schedule)["rows"][0]
        self.assertEqual(updated["recipient_phone"], "(803) 555-0103 ext. 42")
        self.assertNotIn("recipient_text", updated)
        self.assertNotIn("sender_text", updated)
        self.post(phone, root + "/stops/2/delivered", {}, 404)
        self.post(phone, root + "/stops/1/delivered", {"photo": "invalid"}, 400)
        for invalid in (-1, "NaN", "1.001", True):
            self.post(phone, root + "/stops/1/delivered", {"actual_miles": invalid}, 400)
        self.assertEqual(self.get(phone, schedule)["rows"][0]["outcome"], "assigned")
        image = BytesIO()
        Image.new("RGB", (20, 16), "red").save(image, format="PNG")
        encoded = base64.b64encode(image.getvalue()).decode()
        proof = {"photo": encoded, "signature": encoded, "recipient": "Taylor Example",
                 "note": "Handed to recipient.", "actual_miles": "13.75"}
        blocked = self.post(phone, root + "/stops/1/delivered", proof, 409)
        self.assertTrue(blocked["location_required"])
        share = self.post(phone, root + "/location", {"action": "start"})["share_key"]
        proof["location_share_key"] = share
        self.post(phone, root + "/stops/1/delivered", proof, 409)
        self.post(phone, root + "/location", {"action": "update", "share_key": share,
                                            "latitude": 33.49, "longitude": -80.86, "accuracy": 25})
        with self.main.get_rw() as db:
            db.execute("UPDATE delivery_log_locations SET recorded_at='2000-01-01T00:00:00+00:00'")
        self.post(phone, root + "/stops/1/delivered", proof, 409)
        self.post(phone, root + "/location", {"action": "update", "share_key": share,
                                            "latitude": 33.49, "longitude": -80.86, "accuracy": 25})
        second_phone = self.client()
        self.post(second_phone, root + "/session", {"code": "DriverCode1"})
        self.post(second_phone, root + "/stops/1/delivered", proof, 409)
        replacement_share = self.post(phone, root + "/location", {"action": "start"})["share_key"]
        self.post(phone, root + "/stops/1/delivered", proof, 409)
        proof["location_share_key"] = replacement_share
        self.post(phone, root + "/stops/1/delivered", proof, 409)
        self.post(phone, root + "/location", {"action": "update", "share_key": replacement_share,
                                            "latitude": 33.49, "longitude": -80.86, "accuracy": 25})
        self.post(phone, root + "/stops/1/delivered", proof)
        self.assertTrue(self.post(phone, root + "/stops/1/delivered", {**proof, "actual_miles": "15"})["already_delivered"])
        self.assertEqual(self.get(self.owner, "/api/order/1")["detail_status"], "Taken/Delivered")
        stop = self.get(phone, schedule)["rows"][0]
        self.assertEqual((stop["outcome"], stop["actual_miles"]), ("delivered", 13.75))
        report = self.get(self.owner, "/api/reports/mileage?from=2026-11-13&to=2026-11-13")["rows"]
        self.assertEqual([(row["entity_id"], row["estimated_round_trip_miles"], row["actual_miles"], row["reported_by"])
                          for row in report], [(1, 11.5, 13.75, "mobile-driver")])
        self.get(driver, "/api/reports/mileage", 403)
        history = self.get(self.owner, admin)["deliveries"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["note"], proof["note"])
        for kind, mime in (("photo", "image/jpeg"), ("signature", "image/png")):
            path = f"{admin}/proof/1/{kind}"
            self.get(driver, path, 403)
            media = self.owner.get(path)
            self.assertEqual(media.status_code, 200)
            self.assertEqual(media.headers["content-type"], mime)
            self.assertEqual(Image.open(BytesIO(media.content)).size, (20, 16))
        share = self.post(phone, root + "/location", {"action": "start"})["share_key"]
        update = {"action": "update", "share_key": share, "latitude": 33.49, "longitude": -80.86, "accuracy": 25}
        self.post(phone, root + "/location", {**update, "latitude": 91}, 400)
        self.post(phone, root + "/location", update)
        row = next(row for row in self.get(self.owner, admin)["drivers"] if row["id"] == driver_id)
        self.assertTrue(row["sharing"])
        self.assertEqual(row["latitude"], 33.49)
        self.post(phone, root + "/location", {"action": "stop", "share_key": share})
        self.post(phone, root + "/location", update, 409)
        row = next(row for row in self.get(self.owner, admin)["drivers"] if row["id"] == driver_id)
        self.assertFalse(row["sharing"])
        self.assertEqual(row["latitude"], 33.49)
        self.assertEqual(self.owner.put(code_route, json={"code": None}).status_code, 200)
        self.get(phone, root + "/stops", 401)
        self.assertEqual(len(self.get(self.owner, admin)["deliveries"]), 1)

    def test_today_pickup_names_follow_fulfillment_location_not_selling_location(self):
        with self.main.get_rw() as con:
            con.execute("UPDATE orders SET delivery_date=?,order_type=?,selling_location_id=1,fulfillment_location_id=?,delivery_instructions=? WHERE entity_id=1",
                        ("2026-12-17", "In-Store Pickup", self.branch, "Pickup at West Shop"))
        self.post(self.owner, "/api/staff/location", {"location_id": 1})
        rows = self.get(self.owner, "/api/deliveries?date=2026-12-17&all=1&scope=sales")["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["fulfillment_location_id"], self.branch)
        self.assertEqual(rows[0]["fulfillment_location_name"], "West Shop")
        self.assertEqual(rows[0]["delivery_instructions"], "Pickup at West Shop")
        self.post(self.owner, "/api/staff/location", {"location_id": self.branch})
        self.assertEqual(self.get(self.owner, "/api/deliveries?date=2026-12-17&all=1&scope=sales")["rows"], [])

    def test_shared_delivery_schedule_respects_location_and_posts_only_first_completion(self):
        import base64
        from concurrent.futures import ThreadPoolExecutor
        from datetime import datetime, timezone
        from io import BytesIO
        from PIL import Image

        class ShopClock(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = datetime(2026, 11, 14, 1, 30, tzinfo=timezone.utc)
                return instant.astimezone(tz)

        root, admin, day = "/delivery-log/api", "/api/admin/delivery-log", "2026-11-13"
        sessions = []
        for name, code in (("shared-driver-a", "ShareCode1"), ("shared-driver-b", "ShareCode2")):
            _, driver_id, _ = self.add_staff(name, [(1, "driver")])
            self.assertEqual(self.owner.put(f"{admin}/codes/{driver_id}", json={"code": code}).status_code, 200)
            phone = self.client()
            self.post(phone, root + "/session", {"code": code})
            sessions.append((phone, driver_id, name))

        with self.main.get_rw() as con:
            con.execute("""UPDATE orders SET delivery_date='2026-11-14T01:30:00Z',
                order_type='Phone / Delivery',detail_status='Ready for Delivery',shipping_name='Taylor Example',
                shipping_addr_raw='55 Venue Avenue,Example,SC,29115' WHERE entity_id=1""")
            con.executemany("""INSERT INTO orders(entity_id,increment_id,delivery_date,order_type,
                detail_status,is_draft,fulfillment_location_id) VALUES (?,?,?,?,?,?,?)""", [
                (2, "502", day, "Phone / Delivery", "In Progress", 0, 1),
                (3, "503", day, "Phone / Delivery", "Ready for Delivery", 0, self.branch),
                (4, "504", day, "In-Store Pickup", "In Progress", 0, 1),
                (5, "505", day, "Phone / Delivery", "Canceled", 0, 1),
                (6, "506", day, "Phone / Delivery", "In Progress", 1, 1),
                (7, "507", "2026-11-14", "Phone / Delivery", "In Progress", 0, 1),
                (8, "508", day, "Phone / Delivery", "Taken/Delivered", 0, 1),
            ])
            con.execute("INSERT INTO delivery_assignments(entity_id,driver_id,updated_at) VALUES (1,?,?)",
                        (sessions[1][1], self.main.now_iso()))

        for phone, _, _ in sessions:
            with patch("app.delivery_log.datetime", ShopClock):
                default = self.get(phone, root + "/stops")
            self.assertEqual((default["date"], default["today"]), (day, day))
            self.assertEqual([row["entity_id"] for row in default["rows"]], [1, 2, 8])
            self.assertEqual(default["rows"][0]["scheduled_time"], "20:30")
            self.assertEqual(default["rows"][1]["outcome"], "pending")
            self.assertEqual(default["rows"][2]["outcome"], "delivered")
            self.assertEqual([row["entity_id"] for row in self.get(phone, root + "/stops?date=2026-11-14")["rows"]], [7])
            self.get(phone, root + "/stops?date=2026-11-31", 400)
            for blocked in (3, 4, 5, 6):
                self.post(phone, f"{root}/stops/{blocked}/delivered", {"date": day}, 404)
        phone_a, phone_b = (session[0] for session in sessions)
        self.post(phone_a, root + "/stops/7/delivered", {"date": day}, 409)
        share_keys = {driver_id: self.share_driver_location(phone) for phone, driver_id, _ in sessions}
        self.post(phone_a, root + "/stops/1/delivered", {"date": day, "note": "Delivered by another authorized driver.",
                                                       "location_share_key": share_keys[sessions[0][1]]})
        self.assertEqual(self.get(self.owner, "/api/order/1")["delivery_completion"]["driver"], sessions[0][2])

        image = BytesIO()
        Image.new("RGB", (20, 16), "red").save(image, format="PNG")
        photo = base64.b64encode(image.getvalue()).decode()
        with ThreadPoolExecutor(max_workers=2) as pool:
            submissions = [pool.submit(self.post, phone, root + "/stops/2/delivered",
                                       {"date": day, "recipient": name, "actual_miles": 6, "photo": photo,
                                        "location_share_key": share_keys[driver_id]})
                           for phone, driver_id, name in sessions]
            results = [future.result() for future in submissions]
        self.assertEqual(sum(result.get("already_delivered", False) for result in results), 1)
        winner = next(session for session, result in zip(sessions, results) if not result.get("already_delivered"))
        retry = self.post(phone_b, root + "/stops/2/delivered", {"date": day, "recipient": "Replacement", "actual_miles": 9})
        self.assertTrue(retry["already_delivered"])
        for phone, _, _ in sessions:
            stop = next(row for row in self.get(phone, root + "/stops?date=" + day)["rows"] if row["entity_id"] == 2)
            self.assertEqual((stop["outcome"], stop["delivered_by"], stop["actual_miles"]), ("delivered", winner[2], 6))
            self.assertTrue(stop["delivered_local"])
        delivery = self.get(self.owner, "/api/order/2")["delivery_completion"]
        self.assertEqual((delivery["driver"], delivery["recipient"], delivery["has_photo"], delivery["has_signature"]),
                         (winner[2], winner[2], 1, 0))
        office, _, _ = self.add_staff("delivery-office", [(1, "sales")])
        other_office, _, _ = self.add_staff("delivery-west-office", [(self.branch, "sales")])
        self.assertEqual(office.get("/api/order/2/delivery-proof/photo").headers["content-type"], "image/jpeg")
        self.assertEqual(office.get("/api/order/2/delivery-proof/signature").status_code, 404)
        self.assertEqual(other_office.get("/api/order/2/delivery-proof/photo").status_code, 403)
        self.assertEqual(phone_a.get("/api/order/2/delivery-proof/photo").status_code, 303)
        with self.main.get_db() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM delivery_log_proof WHERE entity_id=2").fetchone()[0], 1)

    def test_paper_delivery_can_be_recorded_before_order_and_linked_without_losing_proof(self):
        import base64
        from io import BytesIO
        from uuid import uuid4
        from PIL import Image

        root, history, admin = "/delivery-log/api", "/api/delivery-history", "/api/admin/delivery-history"
        day = "2020-02-28"
        desk, _, _ = self.add_staff("clock-desk", [(self.branch, "timeclock_only")])
        phones = []
        for name, location, code in (("paper-driver", 1, "PaperCode1"), ("other-driver", self.branch, "PaperCode2")):
            _, driver, _ = self.add_staff(name, [(location, "driver")])
            self.assertEqual(self.owner.put(f"/api/admin/delivery-log/codes/{driver}", json={"code": code}).status_code, 200)
            phone = self.client()
            self.post(phone, root + "/session", {"code": code})
            phones.append((phone, driver))
        (phone, driver), (other, _) = phones
        image = BytesIO()
        Image.new("RGB", (20, 12), "blue").save(image, format="PNG")
        proof = base64.b64encode(image.getvalue()).decode()
        entry = {"date": day, "time": "14:30", "location_id": 1, "destination": "Taylor Example",
                 "address": "12 Paper Street", "ticket_reference": "PT-42", "recipient": "Alex",
                 "actual_miles": 4, "request_key": uuid4().hex, "photo": proof}

        self.get(desk, history + "?date=" + day)
        self.assertEqual(other.get(history).status_code, 303)
        self.post(other, root + "/paper", entry, 403)
        self.post(phone, root + "/paper", entry, 409)
        entry["location_share_key"] = self.share_driver_location(phone)
        created = self.post(phone, root + "/paper", entry)
        self.assertEqual(self.post(phone, root + "/paper", {**entry, "destination": "Duplicate"}), created)
        record_id = created["id"]
        paper_endpoint = f"{admin}/paper/{record_id}"
        proof_path = f"{history}/proof/paper/{record_id}"
        mobile_proof = f"{root}/proof/paper/{record_id}"
        self.assertEqual(other.get(mobile_proof + "/photo").status_code, 404)
        self.post(other, mobile_proof, {"signature": proof}, 404)
        self.post(phone, mobile_proof, {"signature": proof}, 409)
        self.post(phone, mobile_proof, {"signature": proof, "location_share_key": entry["location_share_key"]})
        self.assertEqual(phone.get(mobile_proof + "/signature").headers["content-type"], "image/png")
        original_photo = desk.get(proof_path + "/photo")
        self.assertEqual(original_photo.headers["content-type"], "image/jpeg")
        z = self.get(desk, history + "?unlinked=true&q=PT-42")["rows"]
        self.assertEqual([(row["record_id"], row["destination"], row["has_signature"]) for row in z],
                         [(record_id, "Taylor Example", 1)])
        self.assertEqual(self.owner.put(paper_endpoint + "/order", json={"entity_id": 99}).status_code, 409)
        self.assertEqual(desk.put(paper_endpoint + "/order", json={"entity_id": 99}).status_code, 403)
        self.assertEqual(phone.get(history).status_code, 303)

        with self.main.get_rw() as con:
            con.executemany("""INSERT INTO orders(entity_id,increment_id,delivery_date,order_type,detail_status,
                fulfillment_location_id,shipping_name,shipping_addr_raw) VALUES (?,?,?,?,?,?,?,?)""", [
                (2, "PT-42", day, "Phone / Delivery", "Ready for Delivery", 1, "Taylor Example", "12 Paper Street"),
                (3, "PT-42-W", day, "Phone / Delivery", "In Progress", self.branch, "Taylor Example", "15 West Street"),
            ])
        self.assertEqual([row["entity_id"] for row in self.get(self.owner, paper_endpoint + "/orders")["rows"]], [2])
        self.assertEqual(self.owner.put(paper_endpoint + "/order", json={"entity_id": 3}).status_code, 409)
        self.assertEqual(self.owner.put(paper_endpoint + "/order", json={"entity_id": 2}).status_code, 200)
        self.assertEqual(self.get(desk, history + "?unlinked=true")["rows"], [])
        order = self.get(self.owner, "/api/order/2")
        self.assertEqual(order["detail_status"], "Taken/Delivered")
        delivered = self.get(self.owner, "/api/orders?status=Taken%2FDelivered")["rows"]
        self.assertIn(2, {row["entity_id"] for row in delivered})
        self.assertEqual(order["delivery_completion"]["ticket_reference"], "PT-42")
        self.assertEqual(self.owner.get("/api/order/2/delivery-proof/photo").content, original_photo.content)
        self.assertEqual(self.owner.get("/api/order/2/delivery-proof/signature").headers["content-type"], "image/png")
        self.assertTrue(self.post(phone, root + "/stops/2/delivered", {"date": day})["already_delivered"])
        stops = self.get(phone, root + "/stops?date=" + day)["rows"]
        self.assertEqual([(stop["entity_id"], stop["outcome"]) for stop in stops], [(2, "delivered")])
        self.assertEqual(self.owner.put(paper_endpoint + "/order", json={"entity_id": None}).status_code, 200)
        self.assertEqual(self.get(self.owner, "/api/order/2")["detail_status"], "Ready for Delivery")
        self.assertEqual(desk.get(proof_path + "/photo").content, original_photo.content)

        self.post(phone, f"{root}/stops/2/delivered", {"date": day, "signature": proof, "location_share_key": entry["location_share_key"]})
        original_signature = self.owner.get("/api/order/2/delivery-proof/signature").content
        self.assertEqual(self.owner.put(paper_endpoint + "/order", json={"entity_id": 2}).status_code, 409)
        self.assertEqual(self.owner.put(paper_endpoint + "/order", json={"entity_id": 2, "use_paper_proof": True}).status_code, 200)
        self.assertEqual(self.owner.get("/api/order/2/delivery-proof/photo").content, original_photo.content)
        self.assertEqual(self.owner.put(paper_endpoint + "/order", json={"entity_id": None}).status_code, 200)
        self.assertEqual(self.owner.get("/api/order/2/delivery-proof/photo").status_code, 404)
        self.assertEqual(self.owner.get("/api/order/2/delivery-proof/signature").content, original_signature)

        edited = {**entry, "driver_id": driver, "ticket_reference": "PT-42 edited", "signature": None}
        self.assertEqual(self.owner.put(paper_endpoint, json=edited).status_code, 200)
        self.assertEqual(desk.get(proof_path + "/signature").status_code, 404)
        self.assertEqual(self.owner.put(paper_endpoint + "/order", json={"entity_id": 2, "use_paper_proof": True}).status_code, 200)
        with self.main.get_rw() as con:
            con.execute("DELETE FROM delivery_log_proof WHERE entity_id=2")
            con.execute("DELETE FROM delivery_assignments WHERE entity_id=2")
            con.execute("DELETE FROM order_versions WHERE entity_id=2")
            con.execute("DELETE FROM orders WHERE entity_id=2")
        self.assertEqual(self.get(desk, history + "?unlinked=true")["rows"][0]["ticket_reference"], "PT-42 edited")
        self.assertEqual(self.owner.put(paper_endpoint, json={"remove": True}).status_code, 200)
        self.assertEqual(desk.get(proof_path + "/photo").status_code, 404)

    def test_mobile_delivery_code_rate_limit_and_https(self):
        root = "/delivery-log/api"
        phone = self.client()
        for _ in range(8):
            self.post(phone, root + "/session", {"code": "WrongCode"}, 401)
        self.post(phone, root + "/session", {"code": "WrongCode"}, 429)
        self.assertEqual(phone.post(root + "/session", json={"code": "WrongCode"},
            headers={"Origin": "https://another.example.test"}).status_code, 403)
        http = TestClient(self.main.app, base_url="http://pos.example.test", follow_redirects=False)
        self.assertEqual(http.get("/delivery-log").status_code, 403)

    def test_first_login_limits_access_and_invalidates_old_credentials(self):
        # Rehearse a clean install independently from the configured upgrade used in setUp.
        fresh = Path(self.main.DB).with_name("fresh.sqlite")
        with sqlite3.connect(fresh) as con:
            con.executescript(Path("src/schema.sql").read_text())
        with patch.object(self.main, "DB", str(fresh)), patch.object(self.main, "ARGON_HASH", None):
            client = self.client()
            self.assertEqual(client.get("/").headers["location"], "/setup/network")
            page = client.get("/setup/network")
            self.assertEqual(page.status_code, 200)
            path = self.main.INITIAL_PASSWORD_FILE
            password = path.read_text().strip()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertGreaterEqual(len(password), 24)
            self.assertNotIn(password, page.text)
            setup = client.post("/setup/network", data={"username": "admin", "password": password,
                "access_mode": "https"})
            self.assertEqual(setup.headers["location"], "/login")
            self.sign_in_temporary(client, "admin", password)
            parallel = self.client()
            self.sign_in_temporary(parallel, "admin", password)
            self.assertEqual(client.get("/").headers["location"], "/password/change")
            self.assertEqual(client.get("/print/1/invoice").headers["location"], "/password/change")
            self.get(client, "/api/staff/session", 403)
            self.post(client, "/api/staff/password", {"current_password": password, "password": "other password"}, 403)
            self.post(client, "/api/settings", {"tax_rate": "0"}, 403)
            same = client.post("/password/change", data={"current_password": password,
                "password": password, "confirmation": password})
            self.assertEqual(same.status_code, 400)
            self.change_temporary_password(client, password, "new owner password")
            self.assertFalse(path.exists())
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(parallel.get("/api/staff/session").status_code, 303)
            self.assertIsNone(self.main.verify_staff_credentials("admin", password))
            self.assertIsNotNone(self.main.verify_staff_credentials("admin", "new owner password"))
            self.main.initialize_locations.cache_clear()
            self.assertEqual(client.get("/").status_code, 200)
            self.assertFalse(path.exists())
            with sqlite3.connect(fresh) as con:
                self.assertEqual(con.execute("SELECT username,must_change_password FROM staff_accounts").fetchall(), [("admin", 0)])

    def test_existing_staff_schema_preserves_owner_login(self):
        db = Path(self.main.DB).with_name("legacy-staff.sqlite")
        with sqlite3.connect(db) as con:
            con.executescript(Path("src/schema.sql").read_text())
            con.execute("INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES('access_mode','https','Access','text')")
            con.execute("""CREATE TABLE staff_accounts(
                id INTEGER PRIMARY KEY,username TEXT UNIQUE COLLATE NOCASE,name TEXT NOT NULL,
                password_hash TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1,company_role TEXT)""")
            con.execute("INSERT INTO staff_accounts(username,name,password_hash,company_role) VALUES(?,?,?,'owner')",
                        ("existingowner", "Existing Owner", self.staff.PASSWORDS.hash("existing owner password")))
        with patch.object(self.main, "DB", str(db)), patch.object(self.main, "ARGON_HASH", None):
            client = self.client()
            response = client.post("/login", data={"username": "existingowner", "password": "existing owner password"})
            self.assertEqual(response.headers["location"], "/")
            self.assertEqual(client.get("/").status_code, 200)
            self.assertFalse(self.main.INITIAL_PASSWORD_FILE.exists())
            with sqlite3.connect(db) as con:
                self.assertEqual(con.execute("SELECT username,must_change_password FROM staff_accounts").fetchall(),
                                 [("existingowner", 0)])

    def test_customer_lookups_reuse_the_ledger_and_refresh_after_commits(self):
        body = {"items": [{"name": "Flowers", "price": "20"}], "delivery_charge": "0",
                "order_type": "Walk-In / Taken", "charge_to_house_account": True,
                "new_customer": {"name": "Counter Buyer", "email": "first@example.test"}}
        order = self.post(self.owner, "/api/orders", body)
        entity_id = order["entity_id"]
        customer_id = self.get(self.owner, f"/api/order/{entity_id}")["customer_id"]
        route = "/api/customers?q="
        contacts = "/api/customers/search?q="
        # Ticket opening now warms the same account cache; explicitly test a cold directory.
        self.main.CUSTOMER_DIRECTORY.close()
        ledger = self.main.financials.OrderLedger
        with patch.object(self.main.financials, "OrderLedger", wraps=ledger) as build:
            self.assertEqual(self.get(self.owner, contacts + "first")[0]["customer_id"], customer_id)
            build.assert_not_called()
            self.assertEqual(self.get(self.owner, route + "Counter")["rows"][0]["known_due"], 21.40)
            self.assertEqual(self.get(self.owner, route + "first")["rows"][0]["customer_id"], customer_id)
            build.assert_called_once()
            with sqlite3.connect(self.main.DB) as writer:
                writer.execute("UPDATE customers SET email=? WHERE customer_id=?", ("updated@example.test", customer_id))
            self.assertEqual(self.get(self.owner, contacts + "first"), [])
            self.assertEqual(self.get(self.owner, contacts + "updated")[0]["email"], "updated@example.test")
            self.assertEqual(self.get(self.owner, route + "updated")["rows"][0]["customer_id"], customer_id)
            self.assertEqual(build.call_count, 2)

        self.post(self.owner, "/api/admin/registers", {"name": "Cash counter", "settings": {}})
        self.post(self.owner, f"/api/collections/{entity_id}",
                  {"amount": "10", "method": "check", "request_key": "lookup-refresh-payment"})
        self.assertEqual(self.get(self.owner, route + "updated")["rows"][0]["known_due"], 11.40)

    def test_running_build_revision_is_read_only_and_visible_to_administrators(self):
        sales, _, _ = self.add_staff("build-sales", [(self.branch, "sales")])
        route = "/api/settings"
        revision = "a1" * 20
        with patch.object(self.main, "BUILD_REVISION", revision):
            self.post(self.owner, route, {"build_revision": "b2" * 20})
            rows = {row["key"]: row for row in self.get(self.owner, route)}
            self.assertEqual(rows["build_revision"], {"key": "build_revision", "value": revision, "kind": "status"})
            self.assertNotIn("build_revision", {row["key"] for row in self.get(sales, route)})
            self.assertNotIn("build_revision", {row["key"] for row in self.get(self.owner, route + "?view=location")})
        self.assertEqual(self.client().get(route).status_code, 303)

    def test_admin_can_issue_permanent_six_character_staff_password(self):
        admin, _, _ = self.add_staff("manager", [], "admin")
        path = "/api/admin/staff"
        profile = dict(username="counter", name="Counter",
                       grants=[dict(location_id=1, grant_name="sales")])
        for invalid in ("12345", "x" * 257):
            self.post(admin, path, dict(profile, password=invalid), 400)
        self.post(admin, path, dict(profile, password="123456", must_change_password="false"), 400)
        uid = self.post(admin, path, dict(profile, password="123456"))["id"]
        client = self.client()
        response = client.post("/login", data=dict(username="counter", password="123456"))
        self.assertEqual(response.headers["location"], "/")
        self.get(client, "/api/orders")
        self.post(client, "/api/staff/password", dict(current_password="123456", password="short"), 400)
        self.post(client, "/api/staff/password", dict(current_password="123456", password="abcdef"))
        self.post(admin, path, dict(profile, id=uid, password="654321"))
        self.assertEqual(client.get("/").headers["location"], "/login")
        self.assertEqual(client.post("/login", data=dict(username="counter", password="654321")).headers["location"], "/")
        self.get(client, "/api/orders")

    def test_optional_temporary_password_survives_unrelated_staff_edits(self):
        path = "/api/admin/staff"
        profile = dict(username="newhire", name="New Hire", grants=[dict(location_id=1, grant_name="sales")])
        uid = self.post(self.owner, path, dict(profile, password="abcdef", must_change_password=True))["id"]
        self.post(self.owner, path, dict(profile, id=uid, password="", must_change_password=False))
        client = self.client()
        self.sign_in_temporary(client, "newhire", "abcdef")
        self.get(client, "/api/orders", 403)
        self.assertIn('minlength="6"', client.get("/password/change").text)
        self.change_temporary_password(client, "abcdef", "abcdeZ")
        self.post(self.owner, path, dict(profile, id=uid, password="", must_change_password=True))
        self.get(client, "/api/orders")

    def test_admin_can_clear_existing_prompt_without_replacing_password(self):
        path = "/api/admin/staff"
        admin, _, _ = self.add_staff("supervisor", [], "admin")
        profile = dict(username="pending", name="Pending", grants=[dict(location_id=1, grant_name="sales")])
        uid = self.post(admin, path, dict(profile, password="abc123", must_change_password=True))["id"]
        def required():
            return next(r["must_change_password"] for r in self.get(admin,path)["rows"] if r["id"] == uid)
        self.assertTrue(required())
        client = self.client()
        self.sign_in_temporary(client, "pending", "abc123")
        edit = dict(profile, id=uid, password="", current_password_requires_change=False)
        self.post(admin,path,dict(edit,current_password_requires_change="false"),400)
        self.post(admin,path,edit)
        self.assertFalse(required())
        self.assertEqual(client.get("/").headers["location"], "/login")
        self.assertEqual(client.post("/login",data=dict(username="pending",password="abc123")).headers["location"], "/")
        self.get(client,"/api/orders")
        self.post(admin,path,dict(edit,current_password_requires_change=True))
        self.assertTrue(required())
        self.assertEqual(client.get("/").headers["location"], "/login")
        self.post(admin,path,dict(profile,id=uid,password="xyz123"))
        self.assertFalse(required())
        self.assertEqual(client.post("/login",data=dict(username="pending",password="xyz123")).headers["location"], "/")

    def test_staff_password_reset_requires_rotation_when_requested(self):
        sales, uid, profile = self.add_staff("resetcase", [(self.branch, "sales")])
        self.post(self.owner, "/api/admin/staff", {**profile, "id": uid, "password": "reset password only", "must_change_password": True})
        self.assertEqual(sales.get("/").headers["location"], "/login")
        self.sign_in_temporary(sales, "resetcase", "reset password only")
        self.get(sales, "/api/orders", 403)
        self.change_temporary_password(sales, "reset password only", "permanent after reset")
        self.get(sales, "/api/orders")

    def test_staff_can_sign_in_with_username_or_unique_email(self):
        login_email = "/api/staff/login-email"
        staff_admin = "/api/admin/staff"
        anonymous = self.client()
        self.assertIn("Username or email", anonymous.get("/login").text)
        self.assertEqual(anonymous.post(login_email, json={"email": "owner@example.test"}).status_code, 303)
        owner_email = {"email": " Owner@Example.Test ", "current_password": "owner password long"}
        self.post(self.owner, login_email, {**owner_email, "current_password": "wrong"}, 401)
        self.assertEqual(self.post(self.owner, login_email, owner_email), {"email": "owner@example.test"})
        login = self.client()
        response = login.post("/login", data={"username": " OWNER@EXAMPLE.TEST ", "password": "owner password long"})
        self.assertEqual(response.headers["location"], "/")
        self.assertTrue(self.get(login, "/api/staff/session")["owner"])

        admin_profile = {"username": "local-admin", "name": "Local Administrator",
                         "password": "initial admin password", "must_change_password": True, "company_role": "admin", "email": "admin@example.test"}
        admin_id = self.post(self.owner, staff_admin, admin_profile)["id"]
        admin = self.client()
        self.sign_in_temporary(admin, "ADMIN@example.test", "initial admin password")
        self.post(admin, login_email, {"email": "another@example.test"}, 403)
        self.change_temporary_password(admin, "initial admin password", "permanent admin password")
        admin_session = self.get(admin, "/api/staff/session")
        self.assertTrue(admin_session["admin"])
        self.assertEqual(admin_session["staff_id"], admin_id)
        for identifier in ("local-admin", "Admin@example.test"):
            client = self.client()
            result = client.post("/login", data={"username": identifier, "password": "permanent admin password"})
            self.assertEqual(result.headers["location"], "/")
            self.assertEqual(self.get(client, "/api/staff/session")["staff_id"], admin_id)

        sales, sales_id, sales_profile = self.add_staff("counter@example.test", [(1, "sales")])
        self.post(self.owner, staff_admin, {**sales_profile, "id": sales_id, "password": None,
                  "email": "COUNTER-LOGIN@example.test"})
        self.post(self.owner, staff_admin, {**sales_profile, "id": sales_id, "password": None})
        self.assertEqual(self.get(sales, "/api/staff/session")["email"], "counter-login@example.test")
        employee = self.client()
        result = employee.post("/login", data={"username": "COUNTER-LOGIN@example.test",
                                               "password": "staff permanent password"})
        self.assertEqual(result.headers["location"], "/")
        self.assertEqual(self.get(employee, "/api/staff/session")["staff_id"], sales_id)
        self.post(employee, login_email, {"email": "Admin@example.test", "current_password": "staff permanent password"}, 409)
        self.post(self.owner, staff_admin, {**admin_profile, "id": admin_id, "password": None,
                  "email": "Counter@Example.Test"}, 409)
        self.post(self.owner, staff_admin, {**admin_profile, "id": admin_id, "password": None,
                  "username": "Owner@Example.Test"}, 409)
        self.post(employee, login_email, {"email": "", "current_password": "staff permanent password"})
        self.assertIsNone(self.main.verify_staff_credentials("counter-login@example.test", "staff permanent password"))
        self.assertEqual(self.main.verify_staff_credentials("counter@example.test", "staff permanent password")["id"], sales_id)

    def test_role_and_location_revocation(self):
        sales, uid, profile = self.add_staff("counter", [(self.branch,"sales")])
        self.get(sales, "/api/staff/session")
        self.get(sales, "/api/orders")
        self.assertEqual(sales.get("/").status_code, 200)
        self.get(sales, "/api/order/1",403)
        self.get(sales, "/print/1/invoice",403)
        self.assertEqual(sales.get("/api/orders", headers={"X-POS-Location":"1"}).status_code,409)
        self.get(sales, "/api/reports/summary",403)
        self.get(sales, "/api/collections/lookup?reference=500",403)
        self.post(sales, "/api/staff/location", {"location_id":1},403)
        self.post(sales, "/api/settings", {"tax_rate":"20"},403)
        self.post(self.owner, "/api/admin/staff", {**profile,"id":uid,"active":False})
        self.assertEqual(sales.get("/api/orders").status_code,303)
        with sqlite3.connect(self.main.DB) as con:
            self.assertEqual(con.execute("SELECT selling_location_id,fulfillment_location_id,grand_total FROM orders WHERE entity_id=1").fetchone(),(1,1,20))
            self.assertEqual(con.execute("SELECT collection_location_id,amount FROM payments WHERE entity_id=1").fetchone(),(1,20))

    def test_take_order_uses_the_signed_in_employee(self):
        cashier, _, _ = self.add_staff("intake-counter", [(self.branch, "sales")])
        shortcuts = self.get(cashier, "/api/shortcuts")
        self.assertIn("Sympathy and Funeral", shortcuts["occasions"])
        self.assertNotIn("Not chosen", shortcuts["occasions"])
        order = self.post(cashier, "/api/orders", {
            "payment_method": "cash",
            "items": [{"name": "Arrangement", "qty": 1, "price": "30.00"}],
            "order_type": "Walk-In / Taken",
            "employee": "Forged employee name",
            "occasion": "Retirement",
            "sympathy_acknowledgment": "Sender Name\n8 Shop Road\nOrangeburg, SC 29115\n803-555-0123",
        })
        detail = self.get(cashier, f"/api/order/{order['entity_id']}")
        self.assertEqual(detail["employee"], "intake-counter")
        self.assertEqual(detail["occasion"], "Retirement")
        self.assertEqual(detail["sympathy_acknowledgment"],
                         "Sender Name\n8 Shop Road\nOrangeburg, SC 29115\n803-555-0123")

    def test_take_order_defaults_to_session_and_allows_any_active_staff_without_changing_permissions(self):
        counter, employee, _ = self.add_staff("pickup-counter", [(1, "sales")])
        designer, other, _ = self.add_staff("west-designer", [(self.branch, "designer")])
        route = "/api/order-taker"
        owner = self.get(self.owner, "/api/staff/session")
        with sqlite3.connect(self.main.DB) as db:
            db.execute("INSERT INTO order_taker_preferences VALUES (?,?,?)", (owner["staff_id"], 1, employee))
        self.assertEqual(self.get(self.owner, route)["selected_id"], owner["staff_id"])
        choices = self.get(counter, route)
        self.assertEqual(choices["selected_id"], employee)
        self.assertIn({"id": other, "name": "west-designer"}, choices["employees"])
        self.assertTrue(all(set(row) == {"id", "name"} for row in choices["employees"]))
        self.get(designer, route, 403)
        sale = {"payment_method": "cash", "payment": {"method": "cash", "amount": "10"},
                "items": [{"name": "Flowers", "price": "25"}], "order_type": "Walk-In / Taken"}
        self.post(designer, "/api/orders", {**sale, "employee_id": owner["staff_id"]}, 403)
        ticket = self.post(counter, "/api/orders", {**sale, "employee_id": other})["entity_id"]
        detail = self.get(self.owner, f"/api/order/{ticket}")
        self.assertEqual(detail["employee"], "west-designer")
        self.assertEqual(detail["selling_location_id"], 1)
        self.assertTrue(any(x["field"] == "employee" and x["actor"] == f"staff:{employee}:pickup-counter"
                            for x in detail["audit"]))
        self.assertEqual(self.get(counter, route)["selected_id"], employee)
        self.get(counter, "/api/admin/staff", 403)
        for fields in ({}, {"employee_id": None}, {"employee_id": ""}):
            eid = self.post(counter, "/api/orders", {**sale, **fields})["entity_id"]
            self.assertEqual(self.get(counter, f"/api/order/{eid}")["employee"], "pickup-counter")
        with sqlite3.connect(self.main.DB) as db:
            db.execute("UPDATE staff_accounts SET active=0 WHERE id=?", (other,))
        self.assertNotIn(other, [x["id"] for x in self.get(counter, route)["employees"]])
        for invalid in (other, True, -1, 2**64, "invalid"):
            self.post(counter, "/api/orders", {**sale, "employee_id": invalid}, 400)

    def test_order_taker_is_recorded_per_ticket_and_pickup_prints_the_schedule(self):
        _, employee, _ = self.add_staff("pickup-counter", [(1, "sales")])
        payload = {"payment_method": "cash", "items": [{"name": "Pickup bouquet", "price": "25"}], "order_type": "Phone / Pickup",
                   "channel_suffix": "PU", "employee_id": employee, "delivery_date": "2026-11-16",
                   "new_customer": {"name": "Pickup buyer"}, "recipient_name": "Hidden Recipient",
                   "recipient_text": "Hidden Recipient", "recipient_lines": ["Hidden Recipient"],
                   "recipient_email": "hidden@example.test", "shipping_address": "Hidden Lane",
                   "shipping_information": "House", "delivery_instructions": "Knock at the side door."}
        self.post(self.owner, "/api/orders", payload, 400)
        self.post(self.owner, "/api/orders", {**payload, "pickup_time": "24:15"}, 400)
        eid = self.post(self.owner, "/api/orders", {**payload, "pickup_time": "15:30"})["entity_id"]
        detail = self.get(self.owner, f"/api/order/{eid}")
        self.assertEqual(detail["employee"], "pickup-counter")
        self.assertEqual(detail["pickup_schedule"], "2026-11-16 · 3:30 PM")
        receipt = self.owner.get(f"/print/{eid}/receipt")
        self.assertEqual(receipt.status_code, 200)
        self.assertIn("Pickup:", receipt.text)
        self.assertIn("3:30 PM", receipt.text)
        settings = self.main.receipt_printing.configuration({})
        thermal = self.main.receipt_printing.format_receipt(settings, {}, detail)
        self.assertIn(b"Pickup: 2026-11-16 3:30 PM", thermal)
        self.post(self.owner, f"/api/order/{eid}/correct", {"field": "pickup_time", "value": "16:45"})
        self.assertEqual(self.get(self.owner, f"/api/order/{eid}")["pickup_schedule"], "2026-11-16 · 4:45 PM")
        self.post(self.owner, f"/api/order/{eid}/correct", {"field": "pickup_time", "value": "15:30"})
        self.assertEqual(detail["shipping_name"], "Hidden Recipient")
        self.assertEqual(detail["shipping_addr_raw"], "Hidden Lane")
        self.assertEqual(detail["recipient_email"], "hidden@example.test")
        self.assertIn("Hidden Recipient", detail["contact_display"]["recipient"])
        self.assertIn("Hidden Lane", detail["contact_display"]["recipient"])
        self.assertIsNone(detail["directions_destination"])
        change = next(item for item in detail["audit"] if item["field"] == "employee")
        self.assertEqual(change["new"], "pickup-counter")
        self.assertTrue(change["actor"].endswith(":admin"))
        for view in ("ticket?format=current", "invoice", "workorder"):
            printed = self.owner.get(f"/print/{eid}/{view}")
            self.assertEqual(printed.status_code, 200)
            self.assertIn("In-Store Pickup", printed.text)
            self.assertIn("2026-11-16 · 3:30 PM", printed.text)
            self.assertIn("Hidden Recipient", printed.text)
            self.assertIn("Hidden Lane", printed.text)
            self.assertNotIn("Delivery signature", printed.text)
        self.assertEqual(self.get(self.owner, "/api/order-taker")["selected_id"],
                         self.get(self.owner, "/api/staff/session")["staff_id"])
        self.assertEqual(self.get(self.owner, f"/api/order/{eid}")["employee"], "pickup-counter")

        with sqlite3.connect(self.main.DB) as db:
            db.execute("""UPDATE orders SET order_type='Walk-In / Pickup', delivery_date='2026-11-15 00:00:00',
                shipping_name='Archived Recipient', shipping_addr_raw='Archived Lane' WHERE entity_id=1""")
        archived = self.owner.get("/print/1/ticket?format=current")
        self.assertEqual(archived.status_code, 200)
        self.assertIn("2026-11-15 · Time not recorded", archived.text)
        self.assertIn("Archived Recipient", archived.text)
        self.assertIn("Archived Lane", archived.text)

    def test_imported_fsn_order_occasion_can_be_corrected_and_cleared(self):
        with sqlite3.connect(self.main.DB) as con:
            con.execute("""UPDATE orders SET increment_id='500-FSN-In',fsn_number='FSN-500',
                           customer_name='Example Sender',sender_email='sender@example.test',
                           sender_text=?,recipient_text='Example Recipient' WHERE entity_id=1""",
                        ("Example Sender\n18 Sender Lane, Example, SC 29115\nHome: (803) 555-0100 / 803-555-0101 (Cell)",))
        before = self.get(self.owner, "/api/order/1")
        self.assertIsNone(before["occasion"])
        self.assertIsNone(before["sympathy_acknowledgment"])
        sales, _, _ = self.add_staff("occasion-counter", [(1, "sales")])
        correction = {"field": "occasion", "value": "Sympathy and Funeral"}
        self.post(sales, "/api/order/1/correct", correction, 403)
        self.post(self.owner, "/api/order/1/correct", correction)
        detail = self.get(self.owner, "/api/order/1")
        expected = "Example Sender\n18 Sender Lane\nExample, SC 29115\n(803) 555-0100\n803-555-0101"
        self.assertEqual(detail["occasion"], correction["value"])
        self.assertEqual(detail["sympathy_acknowledgment"], expected)
        for view in ("ticket?format=current", "workorder"):
            printed = self.owner.get(f"/print/1/{view}")
            self.assertEqual(printed.status_code, 200)
            self.assertIn(correction["value"], printed.text)
            if view.startswith("ticket"):
                acknowledgment = printed.text.split('class="panel acknowledgment"', 1)[1].split("</section>", 1)[0]
                self.assertIn(expected, acknowledgment)
                self.assertNotIn("sender@example.test", acknowledgment)
                self.assertNotIn("Example Recipient", acknowledgment)
        audit = self.get(self.owner, "/api/order/1/audit")["audit"]
        self.assertTrue(any(row["field"] == "occasion" and row["new"] == correction["value"] for row in audit))
        edit_card = {"field": "sympathy_acknowledgment", "value": "Custom acknowledgment"}
        self.post(self.owner, "/api/order/1/correct", edit_card)
        self.post(self.owner, "/api/order/1/correct", {"field": "occasion", "value": "Funeral"})
        self.assertEqual(self.get(self.owner, "/api/order/1")["sympathy_acknowledgment"], edit_card["value"])
        self.post(self.owner, "/api/order/1/correct", {**edit_card, "value": ""})
        self.assertEqual(self.get(self.owner, "/api/order/1")["sympathy_acknowledgment"], expected)
        self.post(self.owner, "/api/order/1/correct", {"field": "occasion", "value": None})
        detail = self.get(self.owner, "/api/order/1")
        self.assertIsNone(detail["occasion"])
        self.assertIsNone(detail["sympathy_acknowledgment"])

    def test_catalog_mutations_are_admin_only_and_bulk_delete_is_atomic(self):
        sales, _, _ = self.add_staff("sales", [(1, "sales")])
        product = {"sku": "ROSE-1", "name": "Garden roses", "price": "25.50", "cost": "9.25", "category": "Flowers"}
        self.post(sales, "/api/catalog", product, 403)
        created = self.post(self.owner, "/api/catalog", product)["product"]
        self.post(self.owner, "/api/catalog", {**product, "sku": "rose-1"}, 409)
        self.post(self.owner, "/api/catalog", {**product, "sku": "BAD", "price": "-1"}, 400)
        self.post(self.owner, "/api/catalog", {**product, "sku": "LILY-2", "name": "Lilies", "cost": ""})
        matches = self.get(sales, "/api/catalog?q=ROSE")
        self.assertIsInstance(matches, list)
        self.assertEqual(matches[0]["price"], 25.50)
        page = self.get(self.owner, "/api/catalog?category=Flowers&page=1")
        self.assertEqual(page["total"], 2)
        rose, lily = page["rows"]
        edit = {**product, "sku": "ROSE-3", "name": "Seasonal roses", "price": "29.95",
                "original_sku": rose["sku"], "original_fn_id": rose["fn_id"]}
        endpoint = f"/api/catalog/products/{rose['id']}"
        self.assertEqual(sales.put(endpoint, json=edit).status_code, 403)
        saved = self.owner.put(endpoint, json=edit)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["product"]["fn_id"], created["fn_id"])
        self.assertEqual(self.get(self.owner, "/api/catalog?q=ROSE")[0]["price"], 29.95)
        with self.main.get_rw() as con:
            con.execute("INSERT INTO order_items(entity_id,name,sku,product_id,price) VALUES (1,?,?,?,?)",
                        (product["name"], product["sku"], created["fn_id"], 25.50))
        selected = {"products": [lily, rose]}
        self.post(sales, "/api/catalog/delete", selected, 403)
        self.post(self.owner, "/api/catalog/delete", selected, 409)
        self.assertEqual(self.get(self.owner, "/api/catalog?page=1")["total"], 2)
        selected["products"][1] = {**rose, "sku": "ROSE-3"}
        self.assertEqual(self.post(self.owner, "/api/catalog/delete", selected)["deleted"], 2)
        self.assertEqual(self.get(self.owner, "/api/catalog?page=1")["total"], 0)
        self.assertEqual(self.get(self.owner, "/api/order/1")["items"][0]["name"], "Garden roses")
        with self.main.get_db() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM audit_log WHERE tbl='catalog'").fetchone()[0], 5)

    def test_proposal_reference_images_are_private_and_print_on_selected_copies(self):
        from base64 import b64encode
        from io import BytesIO
        from PIL import Image
        from PIL.PngImagePlugin import PngInfo

        manager, _, _ = self.add_staff("image-preparer", [(1, "manager")])
        other_branch, _, _ = self.add_staff("image-west", [(self.branch, "manager")])
        sale, _, _ = self.add_staff("image-counter", [(1, "sales")])
        with sqlite3.connect(self.main.DB) as con:
            con.execute("INSERT INTO proposals(entity_id,title,location_id) VALUES(100,'Reception flowers',1)")
            con.execute("INSERT INTO proposals(entity_id,title,location_id) VALUES(101,'Other reception',1)")

        def encoded_png(size):
            buffer = BytesIO()
            info = PngInfo()
            info.add_text("comment", "Private source metadata")
            Image.new("RGBA", size, (90, 150, 100, 0)).save(buffer, "PNG", pnginfo=info)
            return b64encode(buffer.getvalue()).decode("ascii")

        api = "/api/proposal/100"
        picture = {"title": "Example <arrangement>", "caption": "White roses\nwith green foliage",
                   "image": encoded_png((3000, 100)), "include_in_contract": True}
        self.assertEqual(self.get(manager, api)["images"], [])
        self.post(other_branch, api + "/images", picture, 403)
        self.post(sale, api + "/images", picture, 403)
        self.post(manager, api + "/images", {**picture, "image": b64encode(b"<svg></svg>").decode()}, 400)
        self.post(manager, api + "/images", {**picture, "image": encoded_png((6000, 4200))}, 400)
        self.post(manager, api + "/images", {**picture, "include_in_contract": "true"}, 400)
        self.post(manager, api + "/images", {**picture, "image": "a" * (7 * 1024 * 1024)}, 413)
        client_id = self.post(manager, api + "/images", picture)["id"]
        staff_id = self.post(manager, api + "/images", {**picture, "title": "Floor layout", "image": encoded_png((160, 80)),
                                                      "include_in_contract": False})["id"]
        client_url = f"{api}/images/{client_id}"
        staff_url = f"{api}/images/{staff_id}"
        self.assertEqual(self.client().get(staff_url).status_code, 303)
        self.assertEqual(other_branch.get(staff_url).status_code, 403)
        self.assertEqual(manager.get(f"/api/proposal/101/images/{staff_id}").status_code, 404)
        self.assertEqual(other_branch.delete(staff_url).status_code, 403)
        image = manager.get(client_url)
        self.assertEqual(image.status_code, 200)
        self.assertEqual(image.headers["content-type"], "image/png")
        self.assertEqual(image.headers["cache-control"], "private, no-store")
        with Image.open(BytesIO(image.content)) as clean:
            self.assertEqual(clean.width, 2800)
            self.assertEqual(clean.mode, "RGBA")
            self.assertNotIn("comment", clean.info)
        metadata = self.get(manager, api)["images"]
        self.assertEqual([row["id"] for row in metadata], [client_id, staff_id])
        self.assertNotIn("image", metadata[0])

        printable = "/print/proposal/100"
        contract = manager.get(printable + "/contract").text
        self.assertIn(client_url, contract)
        self.assertIn("Example &lt;arrangement&gt;", contract)
        self.assertNotIn(staff_url, contract)
        self.assertIn(staff_url, manager.get(printable + "/worksheet").text)
        self.assertNotIn(client_url, manager.get(printable + "/shopping-list").text)
        edited = manager.put(staff_url, json={"title": "Reception floor plan", "caption": "West entrance",
                                             "include_in_contract": True})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertIn("West entrance", manager.get(printable + "/contract").text)
        self.assertEqual(manager.delete(client_url).status_code, 200)
        self.assertEqual(manager.get(client_url).status_code, 404)
        self.assertNotIn(client_url, manager.get(printable + "/contract").text)

    def test_proposal_creation_wedding_categories_venue_and_notes(self):
        preparer, _, _ = self.add_staff("proposal-preparer", [(1, "events")])
        draft = {"type": "wedding", "title": "Example wedding", "customer_role": "Bride",
                 "new_customer": {"name": "Example Customer", "company": "Example Co", "phone": "8035550100"},
                 "location_name": "Garden Hall", "event_date": "2027-06-12T14:30",
                 "venue": {"address1": "1 Main St", "city": "Orangeburg", "state": "SC", "zip": "29115", "notes": "Side door"}}
        pid = self.post(preparer, "/api/proposals", draft)["entity_id"]
        api = f"/api/proposal/{pid}"
        created = self.get(preparer, api)
        self.assertEqual(created["contract"]["venue"]["state"], "SC")
        self.assertEqual(created["contract"]["customer"]["role"], "Bride")
        sections = self.get(preparer, api + "/sections")["sections"]
        self.assertEqual([x["name"] for x in sections], ["Bridal Flowers", "Bridal Party", "Boutonnieres", "Corsages", "Ceremony", "Reception", "Other", "Delivery/Setup"])
        response = preparer.put(api, json={"notes": "Client notes", "instructions": "Setup instructions", "venue": {**draft["venue"], "city": "Columbia"}})
        self.assertEqual(response.status_code, 200, response.text)
        updated = self.get(preparer, api)
        self.assertEqual(updated["notes"], "Client notes")
        self.assertEqual(updated["instructions"], "Setup instructions")
        self.assertEqual(updated["contract"]["venue"]["city"], "Columbia")
        event = self.post(preparer, "/api/proposals", {"type": "event", "title": "Example event", "empty_sections": True, "new_customer": {"name": "Another Customer"}})["entity_id"]
        self.assertEqual(self.get(preparer, f"/api/proposal/{event}/sections")["sections"], [])

    def test_proposal_status_can_be_updated_without_changing_other_fields(self):
        pid = self.post(self.owner, "/api/proposals", {"type": "event", "title": "Status example",
            "new_customer": {"name": "Sample Customer"}})["entity_id"]
        path = f"/api/proposal/{pid}"
        before = self.get(self.owner, path)
        self.assertEqual(self.owner.put(path, json={"status": 102}).status_code, 200)
        after = self.get(self.owner, path)
        self.assertEqual(after["status"], 102)
        self.assertEqual(after["status_name"], "Proposal Sent")
        self.assertEqual(after["title"], before["title"])
        self.assertEqual(after["grand_total"], before["grand_total"])
        self.assertEqual(self.owner.put(path, json={"status": "not-a-status"}).status_code, 400)

    def test_proposal_existing_customer_contact_edits_remain_on_proposal(self):
        first = self.post(self.owner, "/api/proposals", {"type": "event", "title": "First event",
            "new_customer": {"name": "Sample Customer", "email": "saved@example.test", "street": "1 Main"}})["entity_id"]
        cid = self.get(self.owner, f"/api/proposal/{first}")["primary_customer_id"]
        details = {"name": "Sample Customer", "email": "event@example.test", "phone": "8035550100",
                   "street": "2 Oak", "address2": "Suite 3", "city": "Orangeburg", "state": "SC", "zip": "29115"}
        second = self.post(self.owner, "/api/proposals", {"type": "event", "title": "Second event",
            "customer_id": cid, "customer_details": details})["entity_id"]
        proposal = self.get(self.owner, f"/api/proposal/{second}")
        self.assertEqual(proposal["primary_customer_id"], cid)
        self.assertEqual(proposal["contract"]["customer"]["email"], "event@example.test")
        self.assertIn("Suite 3", proposal["contract"]["customer"]["address"])
        with self.main.get_db() as db:
            row = db.execute("SELECT name,email,street FROM customers WHERE customer_id=?", (cid,)).fetchone()
            self.assertEqual(tuple(row), ("Sample Customer", "saved@example.test", "1 Main"))

    def test_proposal_retainer_or_deposit_is_separate_from_recorded_payments(self):
        preparer, _, _ = self.add_staff("preparer", [(1, "events")])
        deposit = {"kind": "retainer", "amount": "150.25", "due_date": "2027-01-10",
                   "conditions": "Reserves the date.\nRefund terms <as agreed>."}
        draft = {"type": "event", "title": "Winter Dinner", "deposit": deposit,
                 "new_customer": {"name": "Sample Customer"}}
        self.post(preparer, "/api/proposals", {**draft, "deposit": {**deposit, "amount": "0"}}, 400)
        self.post(preparer, "/api/proposals", {**draft, "deposit": {**deposit, "due_date": "2027-02-30"}}, 400)
        pid = self.post(preparer, "/api/proposals", draft)["entity_id"]
        api = f"/api/proposal/{pid}"
        printable = f"/print/proposal/{pid}/contract"
        created = self.get(preparer, api)
        self.assertEqual(created["contract"]["deposit"], {"kind": "retainer", "amount_cents": 15025,
            "due_date": "2027-01-10", "conditions": deposit["conditions"], "apply_to_total": False})
        self.assertEqual(created["total_paid_amount"], 0)
        self.assertEqual(self.get(preparer, f"{api}/payments")["rows"], [])
        printed = preparer.get(printable)
        self.assertEqual(printed.status_code, 200, printed.text)
        for value in ("Retainer", "$150.25", "2027-01-10", "Refund terms &lt;as agreed&gt;."):
            self.assertIn(value, printed.text)
        self.assertEqual(preparer.put(api, json={"deposit": {**deposit, "kind": "deposit", "amount": "50"}}).status_code, 200)
        self.assertIn("Deposit", preparer.get(printable).text)
        self.assertEqual(preparer.put(api, json={"title": "Updated Dinner"}).status_code, 200)
        self.assertEqual(self.get(preparer, api)["contract"]["deposit"]["amount_cents"], 5000)
        self.assertEqual(preparer.put(api, json={"deposit": None}).status_code, 200)
        self.assertIsNone(self.get(preparer, api)["contract"]["deposit"])
        self.assertNotIn("Requested amount", preparer.get(printable).text)

    def test_proposal_deposit_credit_follows_preparer_choice_and_is_recorded_once(self):
        preparer, _, _ = self.add_staff("events", [(1, "events")])
        terms = {"kind": "deposit", "amount": "100", "apply_to_total": False}
        pid = self.post(preparer, "/api/proposals", {"type": "event", "title": "Fall dinner",
            "new_customer": {"name": "Sample Customer"}, "deposit": terms})["entity_id"]
        api = f"/api/proposal/{pid}"
        printable = f"/print/proposal/{pid}/contract"
        self.assertEqual(preparer.put(api, json={"labor": 500, "tax_percentage": 0}).status_code, 200)
        payment = {"kind": "deposit", "amount": "40", "method": "check", "request_id": "deposit-part-1"}
        self.post(preparer, f"{api}/payments", payment, 403)
        self.post(self.owner, f"{api}/payments", {**payment, "kind": "retainer"}, 409)
        self.assertEqual(self.post(self.owner, f"{api}/payments", payment)["total_paid_amount"], 0)
        self.assertIn("Payable separately from the proposal total.", preparer.get(printable).text)
        edited = preparer.put(api, json={"deposit": {**terms, "apply_to_total": True}})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(self.get(preparer, api)["total_paid_amount"], 0)
        print_before_payment = preparer.get(printable).text
        self.assertIn("Applied toward the proposal total when paid.", print_before_payment)
        self.assertIn("<dt>Balance</dt><dd>$500.00", print_before_payment)
        payment = {**payment, "amount": "60.25", "request_id": "deposit-part-2"}
        self.post(self.owner, f"{api}/payments", {**payment, "expected_credit": False}, 409)
        receipt = self.post(self.owner, f"{api}/payments", payment)
        self.assertEqual(receipt["total_paid_amount"], 60.25)
        self.assertEqual(self.post(self.owner, f"{api}/payments", payment), receipt)
        self.post(self.owner, f"{api}/payments", {**payment, "amount": "10"}, 409)
        self.post(self.owner, f"{api}/payments", {"amount": "50", "method": "cash"})
        entries = self.get(preparer, f"{api}/payments")["rows"]
        self.assertEqual([(entry["kind"], entry["applied_to_total"]) for entry in entries],
                         [("deposit", 0), ("deposit", 1), ("payment", 1)])
        self.assertEqual(self.get(preparer, api)["total_paid_amount"], 110.25)
        self.assertIn("<dt>Balance</dt><dd>$389.75", preparer.get(printable).text)

    def test_legacy_proposal_payments_still_apply_to_total_after_upgrade(self):
        with self.main.get_rw() as con:
            con.execute("DROP TABLE proposal_payments")
            con.execute("CREATE TABLE proposal_payments(id INTEGER PRIMARY KEY,proposal_id INTEGER,amount REAL,"
                        "method TEXT,paid_on TEXT,notes TEXT,source TEXT,created_at TEXT)")
            con.execute("INSERT INTO proposals(entity_id,grand_total,total_paid_amount) VALUES(100,150,25)")
            con.execute("INSERT INTO proposal_payments(id,proposal_id,amount) VALUES(1,100,25)")
        self.main.initialize_locations.cache_clear()
        entry = self.get(self.owner, "/api/proposal/100/payments")["rows"][0]
        self.assertEqual((entry["amount"], entry["kind"], entry["applied_to_total"]), (25, "payment", 1))
        self.assertEqual(self.get(self.owner, "/api/proposal/100")["total_paid_amount"], 25)

    def test_print_invoice_and_work_order_use_letter_templates(self):
        prints = Path(self.main.DB).parent / "fixture-prints"
        prints.mkdir()
        with sqlite3.connect(self.main.DB) as con:
            con.execute("""UPDATE orders SET sender_text='Fixture Sender', recipient_text='Fixture Recipient',
                        card_message='With sympathy', delivery_instructions='Use side entrance',
                        design_notes='Use white flowers' WHERE entity_id=1""")
            con.execute("INSERT INTO order_items(entity_id,line_no,name,qty,price,row_total) VALUES(1,1,'White roses',2,10,20)")
        for view in ("invoice", "workorder"):
            with gzip.open(prints / f"1-{view}.html.gz", "wt", encoding="utf-8") as file:
                file.write(f"Original {view} fixture")
        with patch.object(self.main, "PRINTS", prints):
            invoice = self.owner.get("/print/1/invoice")
            workorder = self.owner.get("/print/1/workorder")
            for response, view in ((invoice, "invoice"), (workorder, "workorder")):
                self.assertEqual(response.status_code, 200)
                self.assertIn("size: letter portrait", response.text)
                self.assertIn("White roses", response.text)
                self.assertNotIn(f"Original {view} fixture", response.text)
                self.assertEqual(self.owner.get(f"/print/1/{view}?format=original").text,
                                 f"Original {view} fixture")
            self.assertIn("Amount due", invoice.text)
            self.assertIn("$20.00", invoice.text)
            self.assertIn("Use side entrance", workorder.text)
            self.assertIn("Use white flowers", workorder.text)
            self.assertNotIn("$20.00", workorder.text)
            self.assertNotIn("Unit price", workorder.text)

    def test_order_and_dispatch_display_recover_contact_lines(self):
        import json

        sender = ["Jordan Example", "Willow & Co.", "12 Shop Lane", "Example, SC 29115"]
        recipient = ["Taylor Example", "Magnolia Chapel", "55 Venue Avenue", "Example, SC 29115", "803-555-0102"]
        address = "55 Venue Avenue,Example,SC,29115"
        with sqlite3.connect(self.main.DB) as con:
            con.execute("""UPDATE orders SET order_type='Phone / Delivery', delivery_date='2026-11-12',
                sender_text=?, sender_lines=?, recipient_text=?, recipient_lines=?,
                shipping_name=?, shipping_addr_raw=? WHERE entity_id=1""",
                (" ".join(sender), json.dumps(sender), " ".join(recipient), json.dumps(recipient), recipient[0], address))
        order = self.get(self.owner, "/api/order/1")
        self.assertEqual(order["contact_display"], {"sender": "\n".join(sender), "recipient": "\n".join(recipient)})
        stop = self.get(self.owner, "/api/deliveries?date=2026-11-12")["rows"][0]
        self.assertEqual(stop["recipient_name"], "Taylor Example\nMagnolia Chapel")
        self.assertEqual(stop["display_address"], "55 Venue Avenue\nExample, SC 29115")
        self.assertEqual(stop["directions_destination"], address)
        self.assertNotIn("recipient_lines", stop)
        self.post(self.owner, "/api/order/1/correct", {"field":"recipient_text", "value":"Updated recipient\n22 New Road"})
        self.assertEqual(self.get(self.owner, "/api/order/1")["contact_display"]["recipient"],
                         "Updated recipient\n22 New Road")

    def test_fsn_tokens_survive_legacy_migration_redeployment_and_settings_restore(self):
        import io
        import json
        from zipfile import ZipFile
        from app import fsn

        legacy = fsn.token_path("production")
        legacy.write_text("fixture-persistent-production")
        self.post(self.owner, "/api/settings", {"fsn_enabled": True, "fsn_environment": "production"})
        with self.main.get_rw() as db:
            fsn.migrate(db)
        legacy.unlink()
        relocated = str(Path(self.main.DB).with_name("redeployed-session.key"))
        with patch.dict(os.environ, {"POS_SECRET": relocated, "POS_FSN_PRODUCTION_API_TOKEN": "",
                                     "POS_FSN_API_TOKEN": "", "POS_FSN_ENVIRONMENT": "development"}):
            with self.main.get_rw() as db:
                fsn.migrate(db)
            client = fsn.Client.from_environment(self.main.get_db)
            self.assertEqual((client.environment, client.token), ("production", "fixture-persistent-production"))
            settings = self.get(self.owner, "/api/settings/fsn")
            self.assertTrue(settings["configured"])
            self.assertNotIn("fixture-persistent-production", json.dumps(settings))
            with self.main.get_rw() as db:
                db.execute("INSERT INTO fsn_tokens(environment,token,username) VALUES ('development',?,?)",
                           ("fixture-persistent-development", "fixture-florist"))
                db.executescript(Path("src/schema_reference.sql").read_text())
            archive = self.owner.get("/api/admin/backup/download?category=settings")
            self.assertEqual(archive.status_code, 200)

            def restore(contents):
                headers = {"Content-Type": "application/zip"}
                preview = self.owner.post("/api/admin/backup/preview", content=contents, headers=headers)
                self.assertEqual(preview.status_code, 200, preview.text)
                restored = self.owner.post("/api/admin/backup/restore?category=settings", content=contents,
                    headers={**headers, "X-POS-Restore": "replace", "X-POS-Backup-Digest": preview.json()["digest"]})
                self.assertEqual(restored.status_code, 200, restored.text)

            with self.main.get_rw() as db:
                db.execute("DELETE FROM fsn_tokens")
            restore(archive.content)
            self.assertEqual(fsn.token_for_environment("production", self.main.get_db), "fixture-persistent-production")
            self.assertEqual(fsn.token_for_environment("development", self.main.get_db), "fixture-persistent-development")
            old_archive = io.BytesIO()
            with ZipFile(io.BytesIO(archive.content)) as original, ZipFile(old_archive, "w") as target:
                for name in original.namelist():
                    if name == "data/fsn_tokens.jsonl":
                        continue
                    contents = original.read(name)
                    if name == "manifest.json":
                        manifest = json.loads(contents)
                        del manifest["categories"]["settings"]["tables"]["fsn_tokens"]
                        contents = json.dumps(manifest).encode()
                    target.writestr(name, contents)
            restore(old_archive.getvalue())
            self.assertEqual(fsn.token_for_environment("production", self.main.get_db), "fixture-persistent-production")
            self.post(self.owner, "/api/settings", {"fsn_environment": "development"})
            self.assertEqual(self.get(self.owner, "/api/settings/fsn")["username"], "fixture-florist")

    def test_fsn_environment_token_is_saved_before_environment_changes(self):
        from app import fsn

        self.post(self.owner, "/api/settings", {"fsn_enabled": True, "fsn_environment": ""})
        with patch.dict(os.environ, {"POS_FSN_ENVIRONMENT": "production", "POS_FSN_API_TOKEN": "",
                                     "POS_FSN_PRODUCTION_API_TOKEN": "fixture-env-production",
                                     "POS_FSN_DEVELOPMENT_API_TOKEN": ""}):
            with self.main.get_rw() as db:
                fsn.migrate(db)
        with patch.dict(os.environ, {"POS_FSN_ENVIRONMENT": "development", "POS_FSN_API_TOKEN": "",
                                     "POS_FSN_PRODUCTION_API_TOKEN": "", "POS_FSN_DEVELOPMENT_API_TOKEN": ""}):
            client = fsn.Client.from_environment(self.main.get_db)
            self.assertEqual((client.environment, client.token), ("production", "fixture-env-production"))
            with self.main.get_rw() as db:
                fsn.migrate(db)
            self.assertEqual(fsn.Client.from_environment(self.main.get_db).token, "fixture-env-production")

    def test_fsn_onboarding_verifies_and_saves_token_and_previews_development_orders(self):
        from pathlib import Path
        from urllib.parse import parse_qs
        from app import fsn

        token_url = "/api/settings/fsn/token"
        inbox_url = "/api/settings/fsn/test-inbox"
        credentials = {"environment": "development", "username": "test-florist", "password": "fixture + password"}
        cashier, _, _ = self.add_staff("fsn-onboarding-counter", [(1, "sales")])
        self.post(cashier, token_url, credentials, 403)
        self.post(cashier, inbox_url, {}, 403)
        environment = {"POS_FSN_ENVIRONMENT": "development", "POS_FSN_API_TOKEN": "",
                       "POS_FSN_PRODUCTION_API_TOKEN": "", "POS_FSN_DEVELOPMENT_API_TOKEN": ""}
        with patch.dict(os.environ, environment), patch.object(fsn, "HTTPSConnection") as connector:
            self.post(self.owner, token_url, credentials, 409)
            self.post(self.owner, "/api/settings", {"fsn_enabled": True, "fsn_environment": ""})
            self.post(self.owner, token_url, {**credentials, "environment": "production"}, 409)
            connector.assert_not_called()
            self.post(self.owner, token_url, {**credentials, "password": ""}, 400)
            response = connector.return_value.getresponse.return_value
            response.status = 200
            response.read.side_effect = [b'{"token":"fixture+token"}', b'{"active":true}']
            success = self.post(self.owner, token_url, credentials)
            self.assertEqual(success, {"ok": True, "environment": "development"})
            calls = connector.return_value.request.call_args_list
            self.assertEqual(calls[0].args, ("POST", "/api/API/ForeignSystem.apiGetPosToken"))
            self.assertEqual(parse_qs(calls[0].kwargs["body"].decode()),
                             {"username": ["test-florist"], "password": ["fixture + password"]})
            self.assertEqual(calls[1].args, ("POST", "/api/API/Token.apiCheck"))
            self.assertEqual(parse_qs(calls[1].kwargs["body"].decode()), {"__token": ["fixture+token"]})
            self.assertTrue(all(call.args == ("dev-api.flowershopnetwork.com",) for call in connector.call_args_list))
            with self.main.get_db() as db:
                self.assertEqual(db.execute("SELECT token FROM fsn_tokens WHERE environment='development'").fetchone()[0],
                                 "fixture+token")
            configured = self.get(self.owner, "/api/settings/fsn")
            self.assertTrue(configured["configured"])
            self.assertEqual(configured["environment_override"], "development")
            self.assertEqual(configured["username"], "test-florist")
            response.read.side_effect = [b'{"token":"unverified-replacement"}', b'{"active":false}']
            self.post(self.owner, token_url, credentials, 502)
            self.assertEqual(fsn.token_for_environment("development", self.main.get_db), "fixture+token")

            response.read.side_effect = [b'{"orders":[{"id":"12345","status":"Pending","dateDelivery":"2026-11-30",'
                                         b'"recipient":{"name":"fixture"},"creditCard":{"ccNumber":"sensitive-field"}}]}',
                                         b'{"orders":[]}']
            self.assertEqual(self.post(self.owner, inbox_url, {}), {"orders": [
                {"id": "12345", "status": "Pending", "delivery_date": "2026-11-30"}]})
            self.assertEqual(connector.return_value.request.call_args.args, ("POST", "/api/RelayOrder.apiReceiveOrders"))
            self.assertEqual(parse_qs(connector.return_value.request.call_args.kwargs["body"].decode()),
                             {"__token": ["fixture+token"]})
            self.assertEqual(self.post(self.owner, inbox_url, {}), {"orders": []})

            self.post(self.owner, "/api/settings", {"fsn_environment": "production"})
            self.assertFalse(self.get(self.owner, "/api/settings/fsn")["configured"])
            connector.reset_mock()
            self.post(self.owner, inbox_url, {}, 409)
            connector.assert_not_called()

    def test_fsn_production_auth_diagnostics_do_not_expose_provider_secrets(self):
        import json
        from app import fsn

        url = "/api/settings/fsn/token"
        credentials = {"environment": "production", "username": "fixture-user-secret",
                       "password": "fixture-password-secret"}
        with patch.dict(os.environ, {"POS_FSN_API_TOKEN": "", "POS_FSN_PRODUCTION_API_TOKEN": ""}), \
                patch.object(fsn, "HTTPSConnection") as connector:
            self.post(self.owner, "/api/settings", {"fsn_enabled": True, "fsn_environment": "production"})
            response = connector.return_value.getresponse.return_value
            response.status = 200
            for provider_message, expected in (
                ("Invalid username or password", "authentication failure"),
                ("Shop is not authorized for POS API", "authorization or configuration restriction"),
                ("Account already linked to another POS", "existing registration or token"),
                ("Account locked", "inactive or locked"),
                ("Too many attempts", "request limit"),
                ("An unexpected provider error", "unclassified provider exception"),
            ):
                with self.subTest(provider_message=provider_message):
                    response.read.return_value = json.dumps({"exception": {
                        "message": provider_message + " fixture-user-secret fixture-password-secret",
                        "errors": ["fixture-other-token"]}}).encode()
                    result = self.post(self.owner, url, credentials, 502)["error"]
                    self.assertIn("production token issuance", result)
                    self.assertIn(expected, result)
                    for secret in ("fixture-user-secret", "fixture-password-secret", "fixture-other-token"):
                        self.assertNotIn(secret, result)
                    self.assertFalse(self.get(self.owner, "/api/settings/fsn")["configured"])
            response.read.side_effect = [b'{"token":"fixture-issued-token"}',
                                         b'{"exception":{"message":"Invalid API token fixture-issued-token"}}']
            result = self.post(self.owner, url, credentials, 502)["error"]
            self.assertIn("production token verification", result)
            self.assertNotIn("fixture-issued-token", result)
            self.assertFalse(self.get(self.owner, "/api/settings/fsn")["configured"])
            response.read.side_effect = None
            response.status = 403
            result = self.post(self.owner, url, credentials, 502)["error"]
            self.assertIn("production token issuance returned HTTP 403", result)
            self.assertFalse(self.get(self.owner, "/api/settings/fsn")["configured"])

    def test_fsn_connection_test_uses_server_token_and_admin_access(self):
        from urllib.parse import parse_qs
        from app import fsn

        cashier, _, _ = self.add_staff("fsn-counter", [(1,"sales")])
        self.get(cashier, "/api/settings/fsn", 403)
        self.post(cashier, "/api/settings", {"fsn_enabled": True, "fsn_environment": "production"}, 403)
        self.post(cashier, "/api/settings/fsn/test", {}, 403)
        with patch.dict(os.environ, {"POS_FSN_API_TOKEN": "", "POS_FSN_ENVIRONMENT": "development",
                                     "POS_FSN_DEVELOPMENT_API_TOKEN": ""}):
            self.assertFalse(self.get(self.owner, "/api/settings/fsn")["configured"])
            self.post(self.owner, "/api/settings/fsn/test", {}, 409)
        with patch.dict(os.environ, {"POS_FSN_API_TOKEN": "fixture-token", "POS_FSN_ENVIRONMENT": "development",
                                     "POS_FSN_DEVELOPMENT_API_TOKEN": "", "POS_FSN_PRODUCTION_API_TOKEN": ""}):
            settings = self.get(self.owner, "/api/settings/fsn")
            self.assertEqual(settings, {"enabled": False, "configured": True, "environment": "development",
                                        "environment_override": "", "alert_enabled": True, "alert_sound": "order-received",
                                        "alert_sounds": fsn.ALERT_SOUNDS, "alert_volume": "loud", "alert_volume_percent": 55,
                                        "alert_volumes": fsn.ALERT_VOLUMES, "live_wire_out": False, "username": None})
            client = fsn.Client.from_environment(self.main.get_db)
            with patch.object(fsn, "HTTPSConnection") as connector:
                self.assertIn("disabled", self.post(self.owner, "/api/settings/fsn/test", {}, 409)["error"])
                connector.assert_not_called()
                self.post(self.owner, "/api/settings", {"fsn_enabled":"sometimes"}, 400)
                self.post(self.owner, "/api/settings", {"fsn_enabled":True})
                self.assertTrue(self.get(self.owner, "/api/settings/fsn")["enabled"])
                connection = connector.return_value
                response = connection.getresponse.return_value
                response.status = 200
                response.read.return_value = b'{"active":true}'
                self.assertTrue(self.post(self.owner, "/api/settings/fsn/test", {})["ok"])
                connector.assert_called_once_with("dev-api.flowershopnetwork.com", timeout=10)
                args, kwargs = connection.request.call_args
                self.assertEqual(args, ("POST", "/api/API/Token.apiCheck"))
                self.assertEqual(kwargs["headers"]["Content-Type"], "application/x-www-form-urlencoded; charset=UTF-8")
                self.assertEqual(parse_qs(kwargs["body"]), {b"__token": [b"fixture-token"]})
                client.request("RelayOrder.apiGetOrder", {"orderId": "A & B", "notes[0]": "Café"})
                _, kwargs = connection.request.call_args
                self.assertEqual(kwargs["body"], b"orderId=A+%26+B&notes%5B0%5D=Caf%C3%A9&__token=fixture-token")
                for invalid in (b'{"valid":true}', b'{"active":false}', b'{"active":1}'):
                    response.read.return_value = invalid
                    self.post(self.owner, "/api/settings/fsn/test", {}, 502)
                response.read.return_value = b'{"exception":{"message":"do not show fixture-token"}}'
                failure = self.post(self.owner, "/api/settings/fsn/test", {}, 502)
                self.assertNotIn("fixture-token", failure["error"])
                self.post(self.owner, "/api/settings", {"fsn_enabled":False})
                self.assertFalse(self.get(self.owner, "/api/settings/fsn")["enabled"])
                connector.reset_mock()
                self.post(self.owner, "/api/settings/fsn/test", {}, 409)
                with self.assertRaisesRegex(fsn.ConfigurationError, "disabled"):
                    client.request("RelayOrder.apiReceiveOrders")
                with self.assertRaisesRegex(fsn.ConfigurationError, "disabled"):
                    client.request("RelayOrder.apiSendOrder", {"recipient": "fixture"})
                connector.assert_not_called()

    def test_fsn_environment_selection_keeps_development_and_production_tokens_separate(self):
        from app import fsn

        configured = {"POS_FSN_API_TOKEN": "legacy-development", "POS_FSN_ENVIRONMENT": "development",
                      "POS_FSN_DEVELOPMENT_API_TOKEN": "", "POS_FSN_PRODUCTION_API_TOKEN": ""}
        with patch.dict(os.environ, configured), patch.object(fsn, "HTTPSConnection") as connector:
            self.post(self.owner, "/api/settings", {"fsn_environment": "invalid"}, 400)
            self.post(self.owner, "/api/settings", {"fsn_enabled": True, "fsn_environment": "production"})
            settings = self.get(self.owner, "/api/settings/fsn")
            self.assertEqual(settings["environment"], "production")
            self.assertEqual(settings["environment_override"], "production")
            self.assertFalse(settings["configured"])
            self.post(self.owner, "/api/settings/fsn/test", {}, 409)
            connector.assert_not_called()

            with patch.dict(os.environ, {"POS_FSN_PRODUCTION_API_TOKEN": "production+fixture"}):
                response = connector.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = b'{"active":true}'
                self.assertTrue(self.get(self.owner, "/api/settings/fsn")["configured"])
                self.assertEqual(self.post(self.owner, "/api/settings/fsn/test", {})["environment"], "production")
                connector.assert_called_once_with("api.flowershopnetwork.com", timeout=10)
                self.assertEqual(connector.return_value.request.call_args.kwargs["body"],
                                 b"__token=production%2Bfixture")

            self.post(self.owner, "/api/settings", {"fsn_environment": ""})
            self.assertEqual(self.get(self.owner, "/api/settings/fsn")["environment"], "development")
            self.assertEqual(fsn.Client.from_environment(self.main.get_db).token, "legacy-development")

    def test_guest_receivable_accepts_account_payment_and_retry(self):
        from app import customer_accounts, financials
        with self.main.get_rw() as db, db:
            db.execute("""INSERT INTO orders(entity_id,increment_id,customer_email,guest_email_key,created_at,
                grand_total,base_grand_total,house_account_due_date,source)
                VALUES (99,'guest-99','guest@example.test','guest@example.test','2026-11-01',25,25,'2026-12-01','clone')""")
            accounts = customer_accounts.Accounts(db, financials.OrderLedger(db))
            key = accounts.order_accounts[99]
        path = "/api/collections/accounts/" + key
        self.assertEqual(self.get(self.owner, path)["payable_balance"], 25)
        self.post(self.owner, "/api/staff/register", {"register_id": 1})
        payment = {"method":"cash","amount":"10"}
        quote = self.post(self.owner, path + "/quote", payment)
        body = {**payment, "quote_hash":quote["quote_hash"], "request_key":"guest-payment-fixture"}
        self.post(self.owner, path, body)
        self.assertTrue(self.post(self.owner, path, body)["replayed"])
        self.assertEqual(self.get(self.owner, path)["payable_balance"], 15)

    def test_venue_state_uses_unambiguous_saved_shipping_evidence(self):
        from app import address_shortcuts
        with self.main.get_rw() as db, db:
            db.execute("INSERT INTO shortcut_addresses(entity_id,company,street,city,postcode,full_address,status) VALUES (91,'Example','3379 Columbia','Orangeburg','29118','3379 Columbia, Orangeburg, 29118, US',1)")
            db.execute("INSERT INTO customers(customer_id,name,shipping_raw) VALUES (91,'Buyer','3379 Columbia Orangeburg South Carolina 29118')")
            venues = address_shortcuts.list_active(db)
            venue = next(row for row in venues if row["entity_id"] == 91)
            self.assertEqual(venue["region"], "South Carolina")
            db.execute("INSERT INTO customers(customer_id,name,shipping_raw) VALUES (92,'Other','3379 Columbia Orangeburg Georgia 29118')")
            venue = next(row for row in address_shortcuts.list_active(db) if row["entity_id"] == 91)
            self.assertNotIn("region", venue)

    def test_intake_draft_is_scoped_and_completed_only_once(self):
        key="a"*32
        path="/api/order-drafts/"+key
        payload=dict(fields={"f-sender":"Draft Buyer","f-card":"Thank you","f-fulfillment":"Pickup","intake-employee":"1"},
            items=[{"name":"Roses","qty":1,"price":"30"}],customer_id=None,tax_exempt=False,
            tax_edited=False,ack_edited=False,delivery_fee_override=False)
        self.post(self.owner,"/api/staff/register",{"register_id":1})
        with self.main.get_db() as db:
            counts=tuple(db.execute("SELECT (SELECT count(*) FROM orders),(SELECT count(*) FROM payments)").fetchone())
        def save(draft, revision, expect=200):
            response=self.owner.put(path,json={"revision":revision,"payload":draft})
            self.assertEqual(response.status_code,expect,response.text)
            return response.json()
        self.assertEqual(save(payload,0)["revision"],1)
        self.assertEqual(save(payload,0)["revision"],1)
        self.assertEqual(self.get(self.owner,path)["payload"],payload)
        self.assertEqual(self.get(self.owner,"/api/order-drafts")["rows"][0]["customer_name"],"Draft Buyer")
        with self.main.get_db() as db:
            self.assertEqual(tuple(db.execute("SELECT (SELECT count(*) FROM orders),(SELECT count(*) FROM payments)").fetchone()),counts)
        other,_,_=self.add_staff("draft-other",[(1,"sales")])
        self.get(other,path,404)
        self.assertEqual(self.get(other,"/api/order-drafts")["rows"],[])
        self.post(self.owner,"/api/staff/location",{"location_id":self.branch})
        self.get(self.owner,path,404)
        self.post(self.owner,"/api/staff/location",{"location_id":1})
        save({**payload,"fields":{**payload["fields"],"p-check-number":"123"}},1,409)
        changed={**payload,"fields":{**payload["fields"],"f-card":"Updated message"}}
        self.assertEqual(save(changed,1)["revision"],2)
        save(payload,1,409)
        self.post(self.owner,"/api/staff/register",{"register_id":1})
        checkout={"items":[{"name":"Roses","price":"30"}],"delivery_charge":"0",
            "payment":{"method":"cash","amount":20},"request_key":key,"order_draft_revision":2}
        result=self.post(self.owner,"/api/orders",checkout)
        self.assertEqual(self.post(self.owner,"/api/orders",checkout)["entity_id"],result["entity_id"])
        self.assertEqual(self.get(self.owner,"/api/order-drafts")["rows"],[])
        self.get(self.owner,path,404)
        save(changed,2,409)
        with self.main.get_db() as db:
            self.assertEqual(tuple(db.execute("SELECT (SELECT count(*) FROM orders),(SELECT count(*) FROM payments)").fetchone()),(counts[0]+1,counts[1]+1))

    def test_intake_draft_locks_pending_payment_and_rotates_only_confirmed_decline(self):
        from app import gateway_attempts
        key="c"*32
        path="/api/order-drafts/"+key
        payload=dict(fields={"f-sender":"Pending Card"},items=[],customer_id=None,tax_exempt=False,
            tax_edited=False,ack_edited=False,delivery_fee_override=False)
        self.assertEqual(self.owner.put(path,json={"revision":0,"payload":payload}).status_code,200)
        with self.main.get_rw() as db:
            attempt=gateway_attempts.reserve_production(db,checkout_key=key,merchant="123",amount_cents=1000,
                actor="1",context_hash="f"*64)
        self.get(self.owner,path,409)
        self.assertEqual(self.owner.put(path,json={"revision":1,"payload":payload}).status_code,409)
        self.post(self.owner,path+"/delete",{"revision":1},409)
        self.assertTrue(self.get(self.owner,"/api/order-drafts")["rows"][0]["payment_pending"])
        with self.main.get_rw() as db:
            db.execute("UPDATE gateway_payment_attempts SET status='declined' WHERE id=?",(attempt["id"],))
        result=self.owner.put(path,json={"revision":1,"payload":payload})
        self.assertEqual(result.status_code,200,result.text)
        new_key=result.json()["draft_id"]
        self.assertNotEqual(new_key,key)
        self.get(self.owner,path,404)
        self.assertEqual(self.get(self.owner,"/api/order-drafts/"+new_key)["payload"],payload)

    def test_intake_draft_deletion_rejects_stale_browser(self):
        key="b"*32
        path="/api/order-drafts/"+key
        payload=dict(fields={"f-sender":"Unfinished"},items=[],customer_id=None,tax_exempt=False,
            tax_edited=False,ack_edited=False,delivery_fee_override=False)
        self.assertEqual(self.owner.put(path,json={"revision":0,"payload":payload}).status_code,200)
        self.post(self.owner,path+"/delete",{"revision":1})
        self.get(self.owner,path,404)
        self.assertEqual(self.owner.put(path,json={"revision":0,"payload":payload}).status_code,404)
        self.assertEqual(self.get(self.owner,"/api/order-drafts")["rows"],[])

    def test_custom_tenders_flow_through_checkout_collections_and_reports(self):
        path = "/api/settings/payment-types"
        rows = self.post(self.owner, path, {"name": "Sample card terminal"})["rows"]
        code = next(row["code"] for row in rows if row["custom"])
        self.post(self.owner, path, {"name": " sAmPlE cArD  terminal "}, 400)
        self.post(self.owner, path, {"name": "Credit card"}, 400)
        cashier, _, _ = self.add_staff("payment-types-cashier", [(1, "sales"), (1, "collect")])
        self.get(cashier, path, 403)
        self.post(cashier, path, {"name": "Not an admin"}, 403)
        types = self.get(cashier, "/api/payment-types")
        self.assertEqual(types["credit_mode"], "offline")
        self.assertEqual([row["name"] for row in types["rows"]],
                         ["Cash", "Credit", "Check", "House Account", "Sample card terminal"])

        body = {"items": [{"name": "Arrangement", "price": "30"}], "delivery_charge": "0"}
        custom = {**body, "payment": {"method": code, "amount": 20}}
        self.post(cashier, "/api/staff/register", {"register_id": 1})
        paid = self.post(cashier, "/api/orders", custom)
        house = self.post(cashier, "/api/orders", {**body, "charge_to_house_account": True,
                                                 "new_customer": {"name": "Payment test buyer"}})
        detail = self.get(self.owner, f"/api/order/{paid['entity_id']}")
        self.assertEqual(detail["payments"][0]["method_label"], "Sample card terminal")
        day = detail["financial"]["business_date"]
        billed = self.get(self.owner, f"/api/order/{house['entity_id']}")
        self.assertEqual(billed["financial"]["due"], 32.10)
        account = f"/api/collections/accounts/{billed['customer_id']}"
        self.post(cashier, account + "/quote", {"method":"house_account","amount":10}, 400)
        collection = {"method": code, "amount": 10}
        quote = self.post(cashier, account + "/quote", collection)
        payload = {**collection, "quote_hash": quote["quote_hash"], "request_key": "test-custom-tender-request"}
        self.post(cashier, account, payload)

        result = self.owner.put(path + "/" + code, json={"active": False})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertNotIn(code, [row["code"] for row in self.get(cashier, "/api/payment-types")["rows"]])
        self.post(cashier, "/api/orders/quote", custom, 400)
        self.assertTrue(self.post(cashier, account, payload)["replayed"])

        base = "/api/reports/payment-types"
        custom_report = self.get(self.owner, f"{base}?period=daily&date={day}&payment_type={code}")
        self.assertCountEqual([row["activity"] for row in custom_report["rows"]], ["Checkout payment", "Account collection"])
        self.assertEqual(custom_report["summary"][0]["net_received"], 30)
        house_report = self.get(self.owner, f"{base}?period=custom&from={day}&to={day}&payment_type=house_account")
        self.assertEqual((house_report["summary"][0]["net_received"], house_report["summary"][0]["house_billed"]), (0, 32.10))
        self.assertEqual(self.get(self.owner, f"{base}?period=weekly&date=2026-02-01")["from"], "2026-01-26")
        self.assertEqual(self.get(self.owner, f"{base}?period=monthly&date=2024-02-01")["to"], "2024-02-29")
        self.assertEqual(self.get(self.owner, f"{base}?period=yearly&date=2026-02-01")["to"], "2026-12-31")
        self.get(self.owner, f"{base}?period=custom&from=2026-02-01", 400)
        self.post(self.owner, "/api/staff/location", {"location_id": self.branch})
        self.assertEqual(self.get(self.owner, f"{base}?period=daily&date={day}&payment_type={code}")["total"], 0)

    def test_payment_reports_keep_archive_custom_labels_and_exclude_non_cash_activity(self):
        from app import financials, imported_payments

        day = "2026-11-10"
        with self.main.get_rw() as db, db:
            db.executemany("""INSERT INTO orders(entity_id,increment_id,payment_method,payment_method_print,
                created_at,base_grand_total,grand_total,total_paid,status)
                VALUES (?,?,?,?,?,?,?,?,?)""", [
                (21,"520","apayment_custom_1","Paid by Local Terminal",day,20,20,20,"complete"),
                (22,"521","apayment_custom_1",None,day,25,25,25,"complete"),
                (23,"522-HA","apayment_house","House Account",day,30,30,30,"complete"),
                (24,"523","apayment_custom_1","Paid by Local Terminal",day,40,40,40,"cancelled"),
            ])
            def payment(kind, method, reference, amount):
                return {"Transaction Type": kind, "Payment Method": method, "Order #": reference,
                        "Grand Total": amount, "Order Date": day}
            imported_payments.save_snapshot(db, financials.OrderLedger(db), [
                payment("House Account Payment", "Local Terminal", "522-HA", "$10.00"),
                payment("House Account Payment", "Closed Account Write-Off", "522-HA", "$5.00"),
                payment("Refund", "Local Terminal", "523", "-$40.00"),
            ], day, day, "fixture")
        endpoint = "/api/reports/payment-types"
        data = self.get(self.owner, f"{endpoint}?period=daily&date={day}")
        totals = {row["name"]: row for row in data["summary"]}
        self.assertEqual(totals["Local Terminal"]["net_received"], 55)
        self.assertEqual(totals["House Account"]["house_billed"], 30)
        self.assertEqual(totals["House Account"]["net_received"], 0)
        self.assertEqual(totals["Closed Account Write-Off"]["archive_adjustments"], 5)
        self.assertEqual(totals["Closed Account Write-Off"]["net_received"], 0)
        self.assertNotIn("523", [row["reference"] for row in data["rows"]])
        options = self.get(self.owner, "/api/settings/payment-types")
        self.assertIn("Local Terminal", options["suggested"])
        self.assertNotIn("Closed Account Write-Off", options["suggested"])
        configured = self.post(self.owner, "/api/settings/payment-types", {"name":"Local Terminal"})
        code = next(row["code"] for row in configured["rows"] if row["name"] == "Local Terminal")
        after = self.get(self.owner, f"{endpoint}?period=daily&date={day}&payment_type={code}")
        self.assertEqual(after["summary"][0]["net_received"], 55)

    def test_charge_to_house_account_posts_net_30_receivable_and_no_tender(self):
        with self.main.get_rw() as db:
            db.execute("UPDATE registers SET active=0 WHERE id=1")
        self.post(self.owner, "/api/location/settings", {"credit_card_fee_enabled":"1","credit_card_fee_rate":"3"})
        body = {"items":[{"name":"Arrangement","price":"30"}], "delivery_charge":"0",
                "charge_to_house_account": True, "order_type": "Walk-In / Taken"}
        quote = self.post(self.owner, "/api/orders/quote", body)
        self.assertEqual((quote["grand_total"], quote["house_account_charge"], quote["credit_card_fee"]), (32.1, 32.1, 0))
        self.assertIsNone(quote["payment_total"])
        self.post(self.owner, "/api/orders", body, 400)
        self.post(self.owner, "/api/orders", {**body, "new_customer":{"name":"  "}}, 400)
        self.post(self.owner, "/api/orders/quote", {**body, "payment":{"method":"cash","amount":10}}, 400)
        self.post(self.owner, "/api/orders/quote", {**body, "charge_to_house_account":False,
                  "payment":{"method":"house_account","amount":32.1}}, 400)
        self.post(self.owner, "/api/orders/quote", {**body, "items":[{"name":"Free","price":"0"}]}, 400)

        payload = {**body, "request_key":"test-net-30-checkout", "expected_total":quote["grand_total"],
                   "expected_payment_total":0, "new_customer":{"name":"House Buyer","street":"44 Test Lane"}}
        order = self.post(self.owner, "/api/orders", payload)
        self.assertEqual(self.post(self.owner, "/api/orders", payload), order)
        eid = order["entity_id"]
        detail = self.get(self.owner, f"/api/order/{eid}")
        finance = detail["financial"]
        due_date = (date.fromisoformat(finance["business_date"]) + timedelta(days=30)).isoformat()
        self.assertEqual((finance["house_account_due_date"], finance["paid"], finance["due"]), (due_date, 0, 32.1))
        self.assertEqual(finance["flags"], [])
        self.assertEqual(finance["payment_source"], "Billed to house account")
        self.assertEqual(detail["payments"], [])
        self.assertEqual(detail["payment_method"], "house_account")
        self.assertIsNone(detail["register_id"])
        key = f"customer:{detail['customer_id']}"
        account_url = f"/api/customer-account?key={key}"
        account = self.get(self.owner, account_url)
        self.assertEqual(account["known_due"], 32.1)
        self.assertEqual(account["house_account"]["open_balance"], 32.1)
        self.assertEqual(account["history"]["rows"][0]["house_account_due_date"], due_date)
        report = self.get(self.owner, "/api/reports/accounts-receivable")
        self.assertEqual((report["open_accounts"], report["open_balance"]), (1, 32.1))
        for url, label in (
            (f"/print/{eid}/invoice", "Net 30"), (f"/print/{eid}/ticket", "House account"),
            (f"/print/{eid}/receipt", "Billed to house account"),
            (f"/print/accounts/{key}/receivables", "Net 30"),
        ):
            with self.subTest(url=url):
                page = self.owner.get(url)
                self.assertEqual(page.status_code, 200)
                self.assertIn(label, page.text)
                self.assertIn(due_date, page.text)

        with self.main.get_rw() as db:
            db.execute("UPDATE registers SET active=1 WHERE id=1")
        self.post(self.owner, "/api/staff/register", {"register_id":1})
        self.post(self.owner, f"/api/collections/{eid}",
                  {"request_key":"test-net-30-collection","method":"check","amount":"10"})
        self.assertEqual(self.get(self.owner, f"/api/order/{eid}")["financial"]["due"], 22.1)
        self.assertEqual(self.get(self.owner, account_url)["known_due"], 22.1)
        self.assertEqual(self.get(self.owner, account_url)["house_account"]["open_balance"], 22.1)
        self.assertEqual(self.get(self.owner, "/api/reports/accounts-receivable")["open_balance"], 22.1)
        other = self.post(self.owner, "/api/orders", {**body, "customer_id":detail["customer_id"]})
        self.assertEqual(self.get(self.owner, f"/api/order/{other['entity_id']}")["customer_id"], detail["customer_id"])

    def test_only_admin_can_permanently_delete_an_order_and_its_dependents(self):
        manager, _, _ = self.add_staff("delete-manager", [(1,"manager")])
        payload = {"items":[{"name":"Delete test arrangement","price":"20"}],"delivery_charge":"0",
                   "new_customer":{"name":"Delete test buyer"},"request_key":"test-delete-checkout",
                   "charge_to_house_account":True,"print_receipt":True,"sympathy_acknowledgment":"Sample"}
        order = self.post(self.owner, "/api/orders", payload)
        eid = order["entity_id"]
        url = f"/api/order/{eid}"
        cid = self.get(self.owner, url)["customer_id"]
        self.assertEqual(manager.request("DELETE",url,json={"confirmed":True}).status_code,403)
        self.assertEqual(self.owner.delete(url).status_code,400)
        self.post(self.owner, "/api/staff/location", {"location_id": self.branch})
        self.assertEqual(self.owner.request("DELETE",url,json={"confirmed":True}).status_code,403)
        self.post(self.owner, "/api/staff/location", {"location_id":1})
        self.post(self.owner, "/api/staff/register", {"register_id":1})
        payment = {"request_key":"test-delete-collection","method":"cash","amount":"5"}
        collection = self.post(self.owner, f"/api/collections/{eid}", payment)["collection_id"]
        self.post(self.owner, f"/api/collections/{eid}/adjustments", {
            "kind":"refund","request_key":"test-delete-refund","collection_id":collection,
            "amount":"1","reason":"Test adjustment"})
        with self.main.get_rw() as db:
            db.execute("INSERT INTO search(rowid,order_ref) VALUES (?,?)", (eid,order["increment_id"]))
            db.execute("INSERT INTO addresses(owner_kind,owner_id,kind,raw) VALUES ('order',?,'billing','Test')", (str(eid),))
            staff_id = db.execute("SELECT id FROM staff_accounts WHERE username='admin'").fetchone()[0]
            db.execute("INSERT INTO delivery_assignments(entity_id,driver_id,updated_at) VALUES (?,?,'2026-11-13')", (eid,staff_id))
            db.execute("INSERT INTO delivery_log_proof(entity_id,driver_id,delivered_at,photo) VALUES (?,?,'2026-11-13',?)",
                       (eid,staff_id,b"proof fixture"))
        reply = self.owner.request("DELETE",url,json={"confirmed":True})
        self.assertEqual(reply.status_code, 409, reply.text)
        self.assertEqual(self.get(self.owner, url)["entity_id"], eid)
        self.assertEqual(self.get(self.owner, "/api/collections")["total_amount"], 4)
        with self.main.get_rw() as db:
            self.assertIsNotNone(db.execute("SELECT 1 FROM invoice_collections WHERE entity_id=?", (eid,)).fetchone())
            self.assertIsNotNone(db.execute("SELECT 1 FROM invoice_adjustments WHERE entity_id=?", (eid,)).fetchone())
            self.assertIsNotNone(db.execute("SELECT 1 FROM delivery_log_proof WHERE entity_id=?", (eid,)).fetchone())
            self.assertEqual(list(db.execute("PRAGMA foreign_key_check")), [])

    def test_admin_cannot_bypass_review_by_deleting_unpaid_archive_order(self):
        with self.main.get_rw() as db:
            db.execute("CREATE TABLE imported_order_ids(source_id INTEGER PRIMARY KEY, entity_id INTEGER REFERENCES orders(entity_id))")
            db.execute("INSERT INTO imported_order_ids VALUES (8,1)")
            db.execute("DELETE FROM payments WHERE entity_id=1")
        self.assertEqual(self.owner.request("DELETE", "/api/order/1", json={"confirmed": True}).status_code, 409)
        with self.main.get_rw() as db:
            self.assertEqual(db.execute('SELECT entity_id FROM orders WHERE entity_id=1').fetchone()[0],1)
            self.assertEqual(self.main.order_numbers.deleted_archived_ids(db), set())
            self.assertEqual(list(db.execute("PRAGMA foreign_key_check")), [])

    def test_house_account_order_and_report_use_verified_statement_balance(self):
        from app import financials, receivables

        with self.main.get_rw() as db:
            db.execute("""INSERT INTO customers(customer_id,name,company,street,city,state,zip)
                       VALUES(10,'Fixture buyer','Fixture buyer','20 Billing Street','Example','SC','29115')""")
            db.execute("UPDATE orders SET customer_id=10,payment_method_print='House Account' WHERE entity_id=1")
        before = self.get(self.owner, "/api/reports/accounts-receivable")
        self.assertTrue(before["archived_balances_missing"])
        self.assertIsNone(self.get(self.owner, "/api/order/1")["financial"]["due"])
        pending = self.get(self.owner, "/api/customers?q=Fixture")["rows"][0]
        self.assertEqual((pending["known_due"], pending["unverified_house_invoices"]), (0, 1))
        review = self.get(self.owner, "/api/customer-account?key=customer:10")
        self.assertEqual(review["house_account"]["archive_review_count"], 1)
        self.assertIsNone(review["history"]["rows"][0]["house_account_due"])

        with self.main.get_rw() as db:
            invoice = receivables.Receivables(db, financials.OrderLedger(db)).invoice(1)
            receivables.save_review(db, 1, 750, invoice["evidence"], "Fixture statement", "2026-11-12")
        after = self.get(self.owner, "/api/reports/accounts-receivable")
        self.assertFalse(after["archived_balances_missing"])
        self.assertEqual((after["open_accounts"], after["open_balance"]), (1, 7.50))
        account = self.get(self.owner, "/api/customer-account?key=customer:10")
        self.assertEqual(account["house_account"]["open_balance"], 7.50)
        self.assertEqual(account["house_account"]["archive_review_count"], 0)
        self.assertEqual(account["history"]["rows"][0]["house_account_due"], 7.50)
        listed = self.get(self.owner, "/api/customers?q=Fixture")["rows"][0]
        self.assertEqual((listed["known_due"], listed["house_account_due"]), (7.50, 7.50))
        self.assertEqual(self.get(self.owner, "/api/collections/accounts/10")["rows"][0]["open_balance"], 7.50)
        order = self.get(self.owner, "/api/order/1")["financial"]
        self.assertTrue(order["balance_verified"])
        self.assertEqual(order["due"], after["open_balance"])
        invoice = self.owner.get("/print/1/invoice")
        self.assertIn('<dt>Billing</dt><dd>House account</dd>', invoice.text)
        self.assertIn('<dt>Amount due</dt><dd>$7.50</dd>', invoice.text)
        self.assertNotIn('<dt>Recorded payment</dt>', invoice.text)
        statement = self.owner.get("/print/accounts/customer:10/receivables")
        self.assertEqual(statement.status_code, 200)
        self.assertIn('size: letter portrait', statement.text)
        self.assertIn('aria-label="Store return address"', statement.text)
        self.assertIn('10 Shop Lane', statement.text)
        self.assertIn('aria-label="Customer mailing address">Fixture buyer<br>20 Billing Street<br>Example, SC 29115', statement.text)
        self.assertIn('Total amount due</th><td class="number">$7.50', statement.text)
        with self.main.get_rw() as db:
            db.execute("UPDATE customers SET name='Jordan Example Willow & Co.',company='Willow & Co.' WHERE customer_id=10")
        statement = self.owner.get("/print/accounts/customer:10/receivables")
        self.assertIn('aria-label="Customer mailing address">Willow &amp; Co.<br>Jordan Example<br>20 Billing Street<br>Example, SC 29115',
                      statement.text)
        with self.main.get_rw() as db:
            receivables.save_late_fee_snapshot(db, "2026-11-12", {("customer:10", "2026-11-11"): 135})
        listed = self.get(self.owner, "/api/customers?q=Jordan")["rows"][0]
        self.assertEqual((listed["known_due"], listed["house_account_due"]), (8.85, 8.85))
        self.assertEqual(self.get(self.owner, "/api/reports/accounts-receivable")["open_balance"], 8.85)
        self.assertEqual(self.owner.post("/api/admin/locations",json={},headers={"Origin":"https://other.example.test"}).status_code,403)

    def test_cancelled_tickets_are_reference_records_and_excluded_from_financial_reports(self):
        from app import financials, imported_payments

        order = self.post(self.owner, "/api/orders", {
            "items": [{"name": "Fixture arrangement", "price": "30"}], "order_type": "Walk-In / Taken",
            "new_customer": {"name": "Fixture buyer"}, "payment": {"method": "cash", "amount": "32.10"}})
        eid = order["entity_id"]
        cid = self.get(self.owner, f"/api/order/{eid}")["customer_id"]
        # Model a historical canceled record without allowing a new paid-order cancellation.
        self.post(self.owner, f"/api/order/{eid}/status", {"status": "Canceled"}, 409)
        with self.main.get_rw() as db:
            db.execute("UPDATE orders SET detail_status='Canceled' WHERE entity_id=?", (eid,))
            db.execute("UPDATE orders SET status=' canceled ', payment_method_print='House Account', total_refunded=20 WHERE entity_id=1")
            db.execute("UPDATE orders SET total_refunded=32.10 WHERE entity_id=?", (eid,))
            ledger = financials.OrderLedger(db)
            event = {"Order #": "500", "Order Date": "Mar 25, 2024", "Transaction Type": "House Account Payment",
                     "Grand Total": "20", "Payment Method": "Check"}
            imported_payments.save_snapshot(db, ledger, [event, {**event, "Transaction Type": "Refund", "Grand Total": "-5"}],
                                             "2024-03-01", "2024-03-31", "fixture")
            key = db.execute("SELECT source_key FROM imported_payment_activity WHERE kind='House Account Payment'").fetchone()[0]

        base = "/api/reports/"
        self.assertEqual({row["entity_id"] for row in self.get(self.owner, base + "cancelled-tickets")["rows"]}, {1, eid})
        totals = self.get(self.owner, base + "summary")["totals"]
        self.assertEqual([totals[field] for field in ("invoices", "billed", "payments", "refunds", "tax", "known_due")], [0] * 6)
        for name in ("daily-sales", "invoices", "payments", "house-account-activity"):
            self.assertEqual(self.get(self.owner, base + name)["rows"], [])
        self.assertEqual(self.get(self.owner, "/api/collections")["total_amount"], 32.10)
        history = self.get(self.owner, f"/api/customer-account?key=customer:{cid}")
        self.assertEqual((history["invoices"], history["payments"], history["refunds"]), (0, 0, 0))
        self.assertEqual(history["history"]["rows"][0]["kind"], "Cancelled")
        self.assertIsNone(history["history"]["rows"][0]["refund"])
        activity = self.get(self.owner, base + "imported-payments")
        self.assertEqual((activity["total"], activity["net_activity"]), (2, 0))
        self.assertTrue(all("Canceled ticket" in row["review"] for row in activity["rows"]))
        self.assertEqual(self.owner.get(f"/print/imported-payments/{key}").status_code, 404)
        self.assertIn("Canceled ticket", self.owner.get(f"/print/{eid}/invoice").text)
        self.assertNotIn("Invoice totals", self.owner.get(f"/print/{eid}/invoice").text)
        self.assertIn("Canceled ticket", self.owner.get(f"/print/{eid}/ticket?format=current").text)
        self.assertEqual(self.owner.get(f"/print/{eid}/receipt").status_code, 409)
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT total_refunded FROM orders WHERE entity_id=?", (eid,)).fetchone()[0], 32.10)
            self.assertEqual(db.execute("SELECT amount FROM payments WHERE entity_id=?", (eid,)).fetchone()[0], 32.10)

    def test_imported_payment_review_bulk_resolution_preserves_activity_and_rechecks_evidence(self):
        from app import financials, imported_payments

        report = "/api/reports/flagged-for-review"
        resolve = report + "/resolve"
        march = {"from": "2024-03-01", "to": "2024-03-31"}
        march_url = report + "?from=2024-03-01&to=2024-03-31"
        first = {"Order #": "unlinked-1", "Order Date": "2024-03-12", "Transaction Type": "House Account Payment",
                 "Grand Total": "10", "Payment Method": "Cash", "Sender": "First Buyer"}
        duplicate = {**first, "Order #": "unlinked-2", "Order Date": "2024-03-10", "Grand Total": "20"}
        other_month = {**first, "Order #": "unlinked-3", "Order Date": "2024-04-06"}
        rows = [first, duplicate, duplicate, other_month]
        with self.main.get_rw() as db:
            imported_payments.save_snapshot(db, financials.OrderLedger(db), rows,
                                             "2024-03-01", "2024-04-30", "fixture-1")

        cashier, _, _ = self.add_staff("payment-review-cashier", [(1, "sales")])
        bookkeeper, _, _ = self.add_staff("payment-review-bookkeeper", [], company="bookkeeper")
        before = self.get(self.owner, "/api/reports/imported-payments")
        balances = self.get(self.owner, "/api/reports/accounts-receivable")
        initial = self.get(bookkeeper, march_url + "&pageSize=1")
        selected_key = initial["rows"][0]["review_key"]
        self.assertEqual(initial["total"], 3)
        self.assertEqual(initial["rows"][0]["source_reference"], "unlinked-1")
        decision = {**march, "review_keys": [selected_key], "reason": "Reviewed the source export."}
        self.post(cashier, resolve, decision, 403)
        self.post(bookkeeper, resolve, {**decision, "reason": " "}, 400)
        self.post(bookkeeper, resolve, {**decision, "review_digest": initial["review_digest"]}, 400)
        self.post(bookkeeper, resolve, {**decision, "review_keys": [selected_key, "0" * 64]}, 409)
        self.assertEqual(self.get(bookkeeper, march_url)["total"], 3)
        self.assertEqual(self.post(bookkeeper, resolve, decision), {"resolved": 1})

        bulk = {**march, "review_digest": initial["review_digest"], "reason": "Identical rows confirmed."}
        self.post(bookkeeper, resolve, bulk, 409)
        pending = self.get(bookkeeper, march_url + "&pageSize=1")
        self.assertEqual((pending["total"], pending["rows"][0]["review_row_count"]), (2, 2))
        self.assertEqual(self.post(bookkeeper, resolve, {**bulk, "review_digest": pending["review_digest"]}),
                         {"resolved": 2})
        self.assertEqual(self.get(bookkeeper, march_url)["total"], 0)
        self.assertEqual(self.get(bookkeeper, report)["total"], 1)

        done = self.get(bookkeeper, march_url + "&review_status=resolved")
        self.assertEqual(done["total"], 3)
        self.assertEqual(done["rows"][0]["resolution_note"], decision["reason"])
        self.assertEqual(done["rows"][1]["resolution_note"], bulk["reason"])
        self.assertIn("payment-review-bookkeeper", done["rows"][1]["reviewed_by"])
        self.assertTrue(done["rows"][1]["reviewed_at"])
        self.assertIn("Identical export rows", done["rows"][1]["review_flags"])
        self.assertEqual(self.get(self.owner, "/api/reports/imported-payments")["net_activity"], before["net_activity"])
        self.assertEqual(self.get(self.owner, "/api/reports/accounts-receivable"), balances)
        with self.main.get_rw() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM audit_log WHERE tbl='imported_payment_review'").fetchone()[0], 2)
            ledger = financials.OrderLedger(db)
            imported_payments.save_snapshot(db, ledger, list(reversed(rows)),
                                             "2024-03-01", "2024-04-30", "fixture-2")
        self.assertEqual(self.get(bookkeeper, march_url)["total"], 0)
        with self.main.get_rw() as db:
            imported_payments.save_snapshot(db, financials.OrderLedger(db), rows + [duplicate],
                                             "2024-03-01", "2024-04-30", "fixture-3")
        reopened = self.get(bookkeeper, march_url)
        self.assertEqual(reopened["total"], 3)
        self.assertTrue(all(row["source_reference"] == "unlinked-2" for row in reopened["rows"]))

    def test_reconciliation_decisions_are_scoped_audited_and_reopen_on_changed_evidence(self):
        from app import financials, imported_payments

        with self.main.get_rw() as db:
            db.execute("UPDATE orders SET payment_method_print='House Account',total_refunded=20 WHERE entity_id=1")
            source = {"Order #": "500", "Order Date": "Mar 25, 2024", "Transaction Type": "Refund",
                      "Grand Total": "-20", "Payment Method": "House Account"}
            imported_payments.save_snapshot(db, financials.OrderLedger(db), [source],
                                             "2024-03-01", "2024-03-31", "fixture")
        report = "/api/reports/reconciliation"
        action = "/api/reconciliation/1/decision"
        query = "q=House-account+refund"
        issue = self.get(self.owner, f"{report}?{query}")["rows"][0]
        self.assertEqual(issue["events"], [{"amount": -20, "date": "2024-03-25"}])
        decision = {key: issue[key] for key in ("flag", "evidence", "revision")}
        decision.update(outcome="resolved", note="Reviewed source receipt Reference 60")
        self.post(self.owner, action, decision, 400)
        decision["refund_classification"] = "account_adjustment"
        counter, _, _ = self.add_staff("issue-counter", [(1, "sales")])
        self.post(counter, action, decision, 403)
        west, _, _ = self.add_staff("issue-west", [(self.branch, "manager")])
        self.post(west, action, decision, 403)
        self.assertEqual(self.get(west, f"{report}?{query}")["rows"], [])
        bookkeeper, _, _ = self.add_staff("issue-bookkeeper", [], company="bookkeeper")
        self.assertTrue(self.get(bookkeeper, report)["can_decide"])
        balances = self.get(self.owner, "/api/reports/accounts-receivable")
        self.post(bookkeeper, action, decision)
        self.post(bookkeeper, action, decision, 409)
        self.assertEqual(self.get(self.owner, f"{report}?{query}")["total"], 0)
        done = self.get(self.owner, f"{report}?{query}&issue_status=resolved")["rows"][0]
        self.assertEqual(done["refund_classification"], "account_adjustment")
        self.assertIn("issue-bookkeeper", done["reviewed_by"])
        self.assertEqual(self.get(self.owner, "/api/reports/accounts-receivable"), balances)
        with self.main.get_rw() as db:
            self.assertEqual(db.execute("SELECT total_refunded FROM orders WHERE entity_id=1").fetchone()[0], 20)
            db.execute("UPDATE payments SET raw='Updated payment evidence' WHERE entity_id=1")
        reopened = self.get(self.owner, f"{report}?{query}")["rows"][0]
        self.assertEqual((reopened["outcome"], reopened["previous_outcome"]), ("open", "resolved"))
        decision = {key: reopened[key] for key in ("flag", "evidence", "revision")}
        self.post(self.owner, action, {**decision, "outcome": "needs_evidence", "note": "Check source payments."})
        self.assertEqual(self.get(self.owner, f"{report}?{query}&issue_status=needs_evidence")["total"], 1)

    def test_receivable_review_keeps_historical_tickets_out_of_current_billing(self):
        from app import financials, imported_payments, receivables

        with self.main.get_rw() as db:
            db.execute("INSERT INTO customers(customer_id,name) VALUES(10,'Fixture House Buyer')")
            db.execute("UPDATE orders SET customer_id=10,payment_method_print='House Account',created_at='2020-02-01' WHERE entity_id=1")
            db.executemany("""INSERT INTO orders(entity_id,increment_id,customer_id,payment_method_print,
                created_at,base_grand_total,source) VALUES(?, ?,10,'House Account',?,20,'archive')""",
                           [(21, "502-HA", "2021-01-01"), (22, "503-HA", "2026-11-13"),
                            (23, "504-HA", "2021-01-01"), (24, "505-HA", "2021-01-01")])
            ledger = financials.OrderLedger(db)
            ar = receivables.Receivables(db, ledger)
            for eid in (1, 24):
                ticket = ar.invoice(eid)
                receivables.save_review(db, eid, 750, ticket["evidence"], "Imported statement as of 2026-11-12",
                                        "2026-11-13", actor="migration")
            receivables.save_late_fee_snapshot(db, "2026-11-12", {("customer:10", "2026-11-11"): 125})
            db.execute("UPDATE orders SET base_grand_total=21 WHERE entity_id=1")
            imported_payments.save_snapshot(db, ledger, [
                {"Transaction Type": "House Account Payment", "Order Date": "Nov 13, 2026", "Grand Total": amount,
                 "Order #": reference, "Payment Method": "Check", "Sender": "Fixture House Buyer"}
                for amount, reference in [("2.00", "504-HA"), ("3.00", "506-HA"), ("1.00", "505-HA")]
            ], "2020-01-01", "2026-11-13", "fixture")

        url = "/api/reports/accounts-receivable"
        summary = self.get(self.owner, url)
        self.assertEqual((summary["open_balance"], summary["open_accounts"], summary["open_invoices"], summary["late_fees"]),
                         (8.75, 1, 1, 1.25))
        self.assertEqual((summary["current_review_count"], summary["archive_review_count"]), (5, 1))
        current = self.get(self.owner, url + "?view=current")
        self.assertEqual({row["increment_id"] for row in current["rows"]}, {"500", "503-HA", "504-HA", "505-HA", "506-HA"})
        archive = self.get(self.owner, url + "?view=archive&q=fixture&from=2021-01-01&to=2021-01-01")
        self.assertEqual([row["increment_id"] for row in archive["rows"]], ["502-HA"])
        self.assertEqual(self.get(self.owner, url + "?view=archive&q=503-HA")["total"], 0)
        detail = self.get(self.owner, "/api/customer-account?key=customer:10")
        self.assertEqual(detail["house_account"]["open_balance"], 8.75)
        self.assertEqual(detail["house_account"]["current_review_count"], 4)
        ticket = next(row for row in detail["history"]["rows"] if row["entity_id"] == 21)
        self.assertIsNone(ticket["house_account_due"])
        sales, _, _ = self.add_staff("report-counter", [(1, "sales")])
        self.get(sales, url + "?view=current", 403)
        self.get(sales, url + "?view=archive", 403)
        self.assertEqual(self.owner.get("/print/accounts/customer:10/receivables").status_code, 200)
        with self.main.get_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM receivable_reviews").fetchone()[0], 2)

    def test_cross_branch_transfer_collection_and_dispatch(self):
        manager, _, _ = self.add_staff("manager", [(1,"manager"),(self.branch,"manager")])
        driver, driver_id, _ = self.add_staff("driver", [(self.branch,"driver")])
        designer, _, _ = self.add_staff("designer", [(self.branch,"designer")])
        payload = {"charge_to_house_account": True, "request_key":"fixture-checkout-main","items":[{"name":"Fixture flowers","price":"30.00"}],"delivery_charge":"0","channel_suffix":"HA",
                   "new_customer":{"name":"Fixture Buyer","email":"buyer@example.test"},"order_type":"Phone / Delivery",
                   "shipping_address":"30 Delivery Street, Example, SC 29115","recipient_name":"Fixture Recipient",
                   "delivery_date":"2026-11-12"}
        order = self.post(manager, "/api/orders", payload)
        eid = order["entity_id"]
        self.assertEqual(self.post(manager, "/api/orders", payload)["entity_id"],eid)
        self.get(driver, f"/api/order/{eid}",403)
        self.get(designer, f"/print/{eid}/invoice",403)
        self.post(driver,f"/api/driver/stops/{eid}",{"outcome":"delivered"},404)
        preview = self.post(manager,f"/api/fulfillment/{eid}/quote",{"location_id":self.branch})
        self.assertFalse(preview["route_required"])
        self.post(manager,f"/api/fulfillment/{eid}/transfer",{"location_id":self.branch,"reason":"West has the stems.","confirmed":True})
        self.post(manager,"/api/staff/location",{"location_id":self.branch})
        self.post(self.owner,"/api/staff/location",{"location_id":self.branch})
        self.post(self.owner,"/api/location/settings",{"shop_addr1":"24 West Main St","shop_addr2":"Example, SC 29115"})
        register = self.post(self.owner,"/api/admin/registers",{"name":"West checkout","settings":{
                  "receipt_mode":"network","receipt_address":"192.168.1.30","receipt_drawer":"pin2"}})["id"]
        self.post(manager,"/api/staff/register",{"register_id":register})
        self.get(manager,f"/api/order/{eid}",403)
        rows = self.get(designer,"/api/production")["rows"]
        self.assertEqual([row["entity_id"] for row in rows],[eid])
        ticket = designer.get(f"/print/{eid}/ticket?format=current")
        self.assertEqual(ticket.status_code,200,ticket.text)
        self.assertIn("24 West Main St",ticket.text)
        self.assertNotIn("32.10",ticket.text)
        workorder = designer.get(f"/print/{eid}/workorder")
        self.assertEqual(workorder.status_code, 200)
        self.assertIn("24 West Main St", workorder.text)
        self.assertIn("Fixture Recipient", workorder.text)
        self.assertNotIn("Fixture Buyer", workorder.text)
        self.assertNotIn("$32.10", workorder.text)
        self.post(designer,f"/api/production/{eid}/ready",{})
        self.post(manager,f"/api/dispatch/{eid}/driver",{"driver_id":driver_id})
        self.post(manager,f"/api/dispatch/{eid}/instructions",{"instructions":"Use side entrance."})
        stops = self.get(driver,"/api/driver/stops")["rows"]
        self.assertEqual([stop["entity_id"] for stop in stops],[eid])
        self.assertNotIn("customer_email",stops[0])
        self.assertEqual(stops[0]["recipient_name"], "Fixture Recipient")
        self.assertEqual(stops[0]["display_address"], "30 Delivery Street\nExample, SC 29115")
        self.assertIn("24 West Main St",stops[0]["directions_origin"])
        self.assertEqual(stops[0]["delivery_instructions"],"Use side entrance.")
        self.post(driver, f"/api/driver/stops/{eid}", {"outcome":"attempted", "note":"Nobody answered.", "actual_miles":"15"})
        self.assertIsNone(self.get(driver, "/api/driver/stops")["rows"][0]["actual_miles"])
        completed = {"outcome":"delivered", "note":"Handed to recipient.", "actual_miles":"0"}
        self.post(driver, f"/api/driver/stops/{eid}", completed)
        self.post(driver, f"/api/driver/stops/{eid}", {**completed, "actual_miles":"4.60"})
        report = self.get(manager, "/api/reports/mileage")["rows"]
        self.assertEqual([(row["entity_id"], row["estimated_round_trip_miles"], row["actual_miles"], row["reported_by"])
                          for row in report], [(eid, None, 0, "driver")])
        self.assertEqual(self.get(manager,f"/api/collections/{eid}")["open_balance"],32.1)
        self.assertEqual(self.get(manager,"/api/collections/lookup?reference="+order["increment_id"])["entity_id"],eid)
        payment = {"request_key":"fixture-collection-1","amount":"15.00","method":"cash"}
        first = self.post(manager,f"/api/collections/{eid}",payment)
        replay = self.post(manager,f"/api/collections/{eid}",payment)
        self.assertEqual(first["collection_id"],replay["collection_id"])
        receipt = f"/api/collections/receipt/{first['collection_id']}"
        with patch.object(self.main.receipt_printing,"send") as send:
            self.post(manager,receipt,{})
            self.assertTrue(self.post(manager,receipt,{})["already_sent"])
            send.assert_called_once()
            printer,payload = send.call_args.args
            self.assertEqual(printer.address,"192.168.1.30")
            self.assertEqual(payload.count(bytes((27,112,0,50,250))),1)
        self.assertEqual(self.get(manager,f"/api/collections/{eid}")["open_balance"],17.1)
        self.assertEqual(self.get(manager,"/api/collections")["total_amount"],15)
        adjust = f"/api/collections/{eid}/adjustments"
        refund = {"kind":"refund","request_key":"fixture-refund-0001","amount":"2.00",
                  "collection_id":first["collection_id"],"reason":"Tender refund confirmed."}
        self.post(manager,adjust,refund,403)
        self.get(manager,adjust,403)
        self.assertNotIn("refund_collection",self.get(manager,"/api/staff/session")["permissions"])
        account_user, _, _ = self.add_staff("account-refunder",[(self.branch,"refund_collection")])
        self.post(account_user,"/api/staff/register",{"register_id":register})
        recorded = self.post(account_user,adjust,refund)
        self.assertEqual(self.post(account_user,adjust,refund)["id"],recorded["id"])
        self.assertEqual(self.get(manager,"/api/collections")["total_amount"],13)
        self.assertEqual(self.get(manager,f"/api/collections/{eid}")["open_balance"],19.1)
        self.post(manager,adjust,{"kind":"write_off","request_key":"fixture-writeoff-01","amount":1,"reason":"Test"},403)
        self.post(manager,f"/api/collections/{eid}",{**payment,"request_key":"fixture-collection-2","amount":"20"},409)
        self.assertEqual(self.get(manager,"/api/reports/summary")["totals"]["billed"],0)
        self.post(manager,"/api/staff/location",{"location_id":1})
        self.assertEqual(self.get(manager,"/api/reports/summary")["totals"]["billed"],52.1)
        self.assertEqual(self.get(manager,"/api/collections")["total_amount"],0)
        self.assertEqual(self.get(manager,f"/api/order/{eid}")["selling_location_id"],1)
        self.post(self.owner,"/api/staff/location",{"location_id":1})
        self.post(self.owner,adjust,{"kind":"write_off","request_key":"fixture-writeoff-01","amount":"4.00","reason":"Approved adjustment."})
        self.assertEqual(self.get(manager,f"/api/order/{eid}")["financial"]["due"],15.1)
        self.assertEqual(self.get(manager,"/api/reports/summary")["totals"]["billed"],52.1)

    def test_order_amounts_and_delivery_ticket_use_archived_data(self):
        with sqlite3.connect(self.main.DB) as con:
            con.execute("""UPDATE orders SET grand_total='$1,234.50',base_grand_total='unavailable',tax=NULL,
                order_type='Phone / Delivery',shipping_addr_raw=? WHERE entity_id=1""",
                ("55 Fixture Ave & Suite 2\nExample, SC 29115",))
            con.execute("INSERT INTO order_items(entity_id,line_no,name,qty,row_total) VALUES(1,1,'Fixture bouquet',1,'$1,234.50')")
            self.main.order_ticket.save_acknowledgment(con, 1, "Fixture Sender\n45 Sender Lane")
        grid = self.get(self.owner, "/api/orders?sort=total")
        self.assertEqual(grid["rows"][0]["grand_total"], 1234.50)
        order = self.get(self.owner, "/api/order/1")
        self.assertEqual(order["financial"]["invoice_total"], 1234.50)
        self.assertIsNone(order["financial"]["tax"])
        review = self.get(self.owner, "/api/reports/reconciliation")
        self.assertIn("Invoice tax is unknown", {row["flag"] for row in review["rows"]})
        prints = Path(self.main.DB).parent / "fixture-prints"
        prints.mkdir()
        with gzip.open(prints / "1-ticket.html.gz", "wt", encoding="utf-8") as file:
            file.write("<!doctype html><html><body>Original ticket fixture — Archived Flower Shop</body></html>")
        with patch.object(self.main, "PRINTS", prints):
            for suffix, original in (("", False), ("?format=current", False), ("?format=original", True)):
                with self.subTest(format=suffix or "default"):
                    response = self.owner.get("/print/1/ticket" + suffix)
                    self.assertEqual(response.status_code, 200)
                    url = unescape(response.text.split('id="ticket-directions" href="', 1)[1].split('"', 1)[0])
                    parts = urlsplit(url)
                    self.assertEqual((parts.netloc, parts.path), ("www.google.com", "/maps/dir/"))
                    params = parse_qs(parts.query)
                    self.assertEqual(params["origin"], ["10 Shop Lane, Example, SC 29115"])
                    self.assertEqual(params["destination"], ["55 Fixture Ave & Suite 2, Example, SC 29115"])
                    self.assertEqual(params["travelmode"], ["driving"])
                    self.assertNotIn("Invoice tax is unknown", response.text)
                    self.assertEqual("Original ticket fixture" in response.text, original)
                    if original:
                        self.assertIn("Archived Flower Shop", response.text)
                    else:
                        self.assertIn("$1,234.50", response.text)
                        acknowledgment = response.text.split('class="panel acknowledgment"', 1)[1].split("</section>", 1)[0]
                        self.assertIn("Fixture Sender\n45 Sender Lane", acknowledgment)
                        self.assertIn("10 Shop Lane", acknowledgment)
                        self.assertNotIn("Archived Flower Shop", response.text)

    def test_fsn_web_tax_appears_in_the_order_and_reconciliation_reports(self):
        reference = "1000012761-FSN-Web"
        with sqlite3.connect(self.main.DB) as con:
            con.execute("""UPDATE orders SET increment_id=?,source='archive',subtotal=111,delivery_charge=10,
                grand_total=129.47,base_grand_total=129.47,tax=NULL WHERE entity_id=1""", (reference,))
        self.assertIsNone(self.get(self.owner, "/api/order/1")["financial"]["tax"])
        with sqlite3.connect(self.main.DB) as con:
            con.execute("INSERT INTO notes(entity_id,kind,text) VALUES(1,'Store Note',?)", (
                "Captured amount of $129.47 online. Order Totals Edit Grand Total $129.47 "
                "Subtotal $111.00 Delivery Charge $10.00 Total Tax $8.47 (7%) $8.47 Cancel OK",
            ))
        order = self.get(self.owner, "/api/order/1")
        self.assertIsNone(order["tax"])
        self.assertEqual(order["financial"]["tax"], 8.47)
        self.assertEqual(order["financial"]["tax_source"], "Captured FSN-Web order totals")
        report = self.get(self.owner, "/api/reports/reconciliation?q=" + reference)
        self.assertNotIn("Invoice tax is unknown", {row["flag"] for row in report["rows"]})
        self.assertIn("$8.47", self.owner.get("/print/1/invoice").text)
        self.assertIn("<b>Tax</b> $8.47", self.owner.get("/print/1/ticket?format=current").text)

    def test_admin_google_keys_are_write_only_and_override_environment(self):
        seller, _, _ = self.add_staff("maps-key-seller", [(1, "sales")])
        endpoint = "/api/settings/google-keys"
        key = "fixture-Routes-administration-key"
        self.get(seller, endpoint, 403)
        self.assertEqual(seller.put(endpoint + "/routes", json={"key": key}).status_code, 403)
        self.assertEqual(self.owner.put(endpoint + "/routes", json={"key": "bad"}).status_code, 400)
        self.assertEqual(self.owner.put(endpoint + "/unknown", json={"key": key}).status_code, 404)
        with patch.dict(os.environ, {"POS_GOOGLE_ROUTES_API_KEY": "fixture-environment", "POS_GOOGLE_PLACES_API_KEY": ""}):
            self.assertEqual(self.get(self.owner, endpoint), {"routes": "environment", "places": "missing"})
            saved = self.owner.put(endpoint + "/routes", json={"key": key})
            self.assertEqual(saved.json(), {"source": "saved"})
            self.assertEqual((self.main.GOOGLE_KEYS_DIR / "google-routes-key").stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.owner.put(endpoint + "/places", json={"key": key}).json(), {"source": "saved"})
            self.assertNotIn(key, self.owner.get("/api/settings").text)
            settings = {row["key"]: row["value"] for row in self.get(seller, "/api/settings?view=location")}
            self.assertEqual(settings["address_suggestions_configured"], "1")
            self.assertEqual(settings["delivery_routing_configured"], "1")
            self.assertNotIn(key, str(settings))
            with patch.object(self.main.address_suggestions, "suggest", return_value=[]) as suggest:
                self.post(seller, "/api/order-address/suggest", {"input": "20 Main", "session": "fixture-address-session"})
            self.assertEqual(suggest.call_args.args[1], key)
            with patch.object(self.main.delivery_routing, "driving_distances", return_value=(1600, 3200)) as routes:
                self.post(seller, "/api/delivery/quote", {"address": "20 Main Street, Example, SC 29115"})
            self.assertEqual(routes.call_args.args[0], key)
            self.assertEqual(self.owner.delete(endpoint + "/routes").json(), {"source": "environment"})
            self.assertEqual(self.owner.delete(endpoint + "/places").json(), {"source": "missing"})
        with self.main.get_db() as con:
            self.assertFalse(con.execute("SELECT 1 FROM audit_log WHERE old=? OR new=?", (key, key)).fetchone())

    def test_sales_staff_can_resolve_google_address_suggestions(self):
        from app import address_suggestions
        seller, _, _ = self.add_staff("address-seller", [(1, "sales")])
        driver, _, _ = self.add_staff("address-driver", [(1, "driver")])
        root = "/api/order-address/"
        query = {"input": "20 Recipient", "session": "fixture-address-session"}
        component = lambda kind, long_text, short_text=None: {
            "types": [kind], "longText": long_text, "shortText": short_text or long_text,
        }
        with patch.dict(os.environ, {"POS_GOOGLE_PLACES_API_KEY": "fixture-places-key"}), patch.object(
                address_suggestions, "places", side_effect=[
                    {"suggestions": [{"placePrediction": {"placeId": "fixture-place", "text": {"text": "20 Recipient St"}}}]},
                    {"addressComponents": [
                        component("street_number", "20"), component("route", "Recipient Street"),
                        component("subpremise", "4"), component("locality", "Orangeburg"),
                        component("administrative_area_level_1", "South Carolina", "SC"), component("postal_code", "29115"),
                        component("postal_code_suffix", "1234"), component("country", "United States", "US"),
                    ]},
                ]) as places:
            self.post(driver, root + "suggest", query, 403)
            self.post(seller, root + "resolve", {"id": "../../places", "session": query["session"]}, 400)
            self.assertEqual(self.post(seller, root + "suggest", query), [{"id": "fixture-place", "label": "20 Recipient St"}])
            fields = self.post(seller, root + "resolve", {"id": "fixture-place", "session": query["session"]})
            self.assertEqual(fields, {"street": "20 Recipient Street", "unit": "4", "city": "Orangeburg",
                                     "state": "SC", "postal": "29115-1234", "country": "US", "attributions": []})
            settings = self.get(seller, "/api/settings?view=location")
            self.assertNotIn("fixture-places-key", str(settings))
        self.assertEqual(places.call_args_list[0].args[3]["sessionToken"], query["session"])
        self.assertIn("sessionToken=fixture-address-session", places.call_args_list[1].args[1])
        with patch.dict(os.environ, {"POS_GOOGLE_PLACES_API_KEY": ""}):
            self.post(seller, root + "suggest", query, 503)

    def test_admin_manages_take_order_designers_and_existing_assignments_are_preserved(self):
        seller, _, _ = self.add_staff("designer-list-seller", [(1, "sales")])
        driver, _, _ = self.add_staff("designer-list-driver", [(1, "driver")])
        endpoint = "/api/settings/order-designers"
        blank = {"designers": [], "default_id": None}
        self.assertEqual(self.get(seller, "/api/order-designers"), blank)
        self.get(driver, "/api/order-designers", 403)
        self.post(seller, endpoint, {"name": "Sam"}, 403)
        self.post(self.owner, endpoint, {"name": "  "}, 400)
        first = self.post(self.owner, endpoint, {"name": " Sam "})["designers"][0]["id"]
        self.post(self.owner, endpoint, {"name": "sam"}, 400)
        options = self.post(self.owner, endpoint, {"name": "Robin"})
        second = options["designers"][0]["id"]
        self.assertNotEqual(second, first)
        self.assertEqual(seller.put(endpoint + "/default", json={"designer_id": first}).status_code, 403)
        for invalid in (True, 2**63, "Sam"):
            self.assertEqual(self.owner.put(endpoint + "/default", json={"designer_id": invalid}).status_code, 400)
        self.assertEqual(self.owner.put(endpoint + "/default", json={"designer_id": first}).json()["default_id"],
                         first)
        self.assertEqual(self.get(seller, "/api/order-designers")["default_id"], first)
        payload = {"payment_method": "cash", "items": [{"name": "Flowers", "price": 20}]}

        def saved_designer(**designer):
            order = self.post(seller, "/api/orders", {**payload, **designer})
            return order["entity_id"], self.get(seller, f"/api/order/{order['entity_id']}")["designer"]

        old_order, name = saved_designer()
        self.assertEqual(name, "Sam")
        self.assertEqual(saved_designer(designer_id=None)[1], None)
        self.assertEqual(saved_designer(designer_id=second)[1], "Robin")
        self.assertEqual(saved_designer(designer="Legacy designer")[1], "Legacy designer")
        renamed = self.owner.put(f"{endpoint}/{first}", json={"name": "Sam Rivera"})
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(saved_designer(designer_id=first)[1], "Sam Rivera")
        self.assertEqual(self.owner.delete(f"{endpoint}/{first}").json()["default_id"], None)
        self.post(seller, "/api/orders", {**payload, "designer_id": first}, 400)
        self.assertEqual(self.get(seller, f"/api/order/{old_order}")["designer"], "Sam")
        self.assertEqual(self.get(seller, "/api/order-designers"),
                         {"designers": [{"id": second,"name": "Robin"}], "default_id": None})

    def test_mileage_only_quote_saves_estimate_without_changing_delivery_charge(self):
        with patch.dict(os.environ, {"POS_GOOGLE_ROUTES_API_KEY": ""}):
            self.post(self.owner, "/api/delivery/quote", {"address": "20 Recipient Street"}, 409)
        seller, _, _ = self.add_staff("mileage-seller", [(1, "sales")])
        destination = "Magnolia Chapel\n20 Recipient Street\nSuite 4\nExample, SC 29115"
        fields = {"company": "Magnolia Chapel", "street": "20 Recipient Street", "unit": "Suite 4",
                  "city": "Example", "state": "SC", "postal": "29115", "country": ""}
        with patch.dict(os.environ, {"POS_GOOGLE_ROUTES_API_KEY": "fixture"}), patch.object(
                self.main.delivery_routing, "driving_distances", return_value=(1600, 3200)) as routes:
            settings = {item["key"]: item["value"] for item in self.get(seller, "/api/settings?view=location")}
            self.assertEqual((settings["delivery_distance_enabled"], settings["delivery_routing_configured"]), ("0", "1"))
            quote = self.post(seller, "/api/delivery/quote", {"address": destination, "address_fields": fields})
        self.assertEqual(routes.call_args.args[2], "20 Recipient Street, Example, SC 29115")
        self.assertEqual((quote["one_way_miles"], quote["round_trip_miles"], quote["charge"], quote["requires_override"]),
                         (0.99, 2.98, None, False))
        directions = urlsplit(quote["directions_url"])
        self.assertEqual((directions.scheme, directions.netloc, directions.path),
                         ("https", "www.google.com", "/maps/dir/"))
        self.assertEqual(parse_qs(directions.query), {
            "api": ["1"], "origin": ["10 Shop Lane, Example, SC 29115"],
            "destination": ["20 Recipient Street, Example, SC 29115"],
            "travelmode": ["driving"],
        })
        body = {"payment_method": "cash", "items": [{"name": "Flowers", "price": "20"}], "order_type": "Phone / Delivery",
                "delivery_date": "2026-11-14", "delivery_charge": "6.50", "shipping_address": destination,
                "delivery_route_quote": quote["token"], "sender_name": "Example Sender",
                "sender_company": "Sender Company", "sender_address": "18 Sender Lane\nExample, SC 29115"}
        saved = self.post(seller, "/api/orders", body)
        other = self.post(seller, "/api/orders", {**body, "shipping_address": destination.replace("20", "21")})
        detail = self.get(seller, f"/api/order/{saved['entity_id']}")
        self.assertEqual(detail["shipping_addr_raw"], destination)
        self.assertEqual(detail["sender_text"], "Example Sender\nSender Company\n" + body["sender_address"] + "\n8035550199")
        self.assertEqual(detail["delivery_charge"], 6.5)
        rows = {row["entity_id"]: row for row in self.get(self.owner, "/api/reports/mileage")['rows']}
        self.assertEqual(rows[saved["entity_id"]]["estimated_round_trip_miles"], 2.98)
        self.assertIsNone(rows[other["entity_id"]]["estimated_round_trip_miles"])

    def test_zip_delivery_and_ticket_origin(self):
        for invalid in ("1234 5", "12345 -1", "12345 1.234", "12345 5\n12345 6", "12345"):
            self.post(self.owner, "/api/settings", {"delivery_zip_prices": invalid}, 400)
        self.post(self.owner, "/api/settings", {"delivery_zip_enabled": "1", "delivery_zip_prices": "01234 0\n29115 7.25",
                  "delivery_local_miles": "1", "delivery_extra_mile_fee": "2", "delivery_default": "10"})
        manager, _, _ = self.add_staff("originmgr", [(1,"manager"), (self.branch,"manager")])
        limited, _, _ = self.add_staff("localmgr", [(1,"manager"), (self.branch,"designer")])
        destination = "20 Columbia Rd, Example, SC 29115-1234, USA"
        def quote(address):
            return self.post(manager, "/api/delivery/quote", {"address": address})
        with patch.object(self.main.delivery_routing, "driving_distances", return_value=(3420,3420)):
            self.assertEqual(quote("1 Main St, Town MA 01234")["charge"], 0)
            self.assertEqual(quote("1 Main St, Town SC 29118")["charge"], 14)
            first = quote(destination)
            self.assertEqual((first["price_zip"], first["charge"]), ("29115", 7.25))
            payload = {"payment_method":"cash", "items":[{"name":"Flowers","price":20}],
                       "order_type":"Phone / Delivery", "shipping_address":destination,
                       "delivery_charge":999, "delivery_route_quote":first["token"]}
            self.post(manager, "/api/location/settings", {"delivery_zip_prices":"29115 8"})
            self.post(manager, "/api/orders", payload, 400)
            payload["delivery_route_quote"] = quote(destination)["token"]
            eid = self.post(manager, "/api/orders", payload)["entity_id"]
            self.post(manager, "/api/staff/location", {"location_id":self.branch})
            self.post(manager, "/api/location/settings", {"shop_addr1":"24 West Main St","shop_addr2":"Example SC 29115",
                      "delivery_zip_prices":"29115 15"})
            self.post(manager, "/api/staff/location", {"location_id":1})
            url = f"/api/fulfillment/{eid}"
            change = {"source_location_id":1, "location_id":self.branch, "confirmed":True, "reason":"Closer store"}
            self.post(limited, url+"/quote", change, 400)
            preview = self.post(manager, url+"/quote", change)
            self.assertEqual(preview["charge"], 15)
            change["token"] = preview["token"]
            self.post(manager, url+"/transfer", change)
            self.post(manager, url+"/transfer", change, 400)
            detail = self.get(manager, f"/api/order/{eid}")
            self.assertEqual((detail["selling_location_id"], detail["fulfillment_location_id"], detail["delivery_charge"]),
                             (1, self.branch, 8))
            change.update(source_location_id=self.branch, location_id=1)
            self.post(limited, url+"/quote", change, 403)
            change["token"] = self.post(manager, url+"/quote", change)["token"]
            self.post(manager, url+"/transfer", change)
            self.assertEqual(self.get(manager, f"/api/order/{eid}")["fulfillment_location_id"], 1)
        with patch.object(self.main.delivery_routing, "driving_distances", return_value=(500000,500000)):
            self.assertTrue(quote(destination)["requires_override"])

    def test_structured_delivery_quote_binds_full_address_and_rejects_mismatched_fields(self):
        self.post(self.owner, "/api/location/settings", {"delivery_distance_enabled": "1"})
        destination = "Simmons Funeral Home\n20 Columbia Road\nRoom 4\nExample, SC 29115"
        fields = {"company": "Simmons Funeral Home", "street": "20 Columbia Road", "unit": "Room 4",
                  "city": "Example", "state": "SC", "postal": "29115"}
        with patch.object(self.main.delivery_routing, "driving_distances", return_value=(3420, 3420)) as routes:
            for invalid in ([], {**fields, "street": "21 Columbia Road"}, {**fields, "unit": "Room 4\n5 Other Road"}):
                self.post(self.owner, "/api/delivery/quote", {"address": destination, "address_fields": invalid}, 400)
            routes.assert_not_called()
            quote = self.post(self.owner, "/api/delivery/quote", {"address": destination, "address_fields": fields})
            self.assertEqual(routes.call_args.args[2], "20 Columbia Road, Example, SC 29115")
        payload = {"payment_method": "cash", "items": [{"name": "Flowers", "price": 20}],
                   "order_type": "Phone / Delivery", "shipping_address": destination, "delivery_route_quote": quote["token"]}
        for before, after in (("Simmons Funeral Home", "Other Chapel"), ("Room 4", "Room 5"),
                              ("20 Columbia Road", "21 Columbia Road"), ("29115", "29118")):
            with self.subTest(change=before):
                failure = self.post(self.owner, "/api/orders", {**payload, "shipping_address": destination.replace(before, after)}, 400)
                self.assertIn("Calculate the delivery route again", failure["error"])
        saved = self.post(self.owner, "/api/orders", payload)
        detail = self.get(self.owner, f"/api/order/{saved['entity_id']}")
        self.assertEqual(detail["shipping_addr_raw"], destination)
        self.assertEqual(detail["delivery_charge"], 10)
        ticket = self.owner.get(f"/print/{saved['entity_id']}/ticket?format=current")
        self.assertEqual(ticket.status_code, 200)
        self.assertIn("Simmons Funeral Home", ticket.text)
        self.assertIn("Room 4", ticket.text)

    def test_delivery_quote_uses_selected_branch_and_cannot_cross_locations(self):
        manager, _, _ = self.add_staff("deliverymgr", [(1,"manager"),(self.branch,"manager")])
        self.post(self.owner, "/api/settings", {"delivery_mileage_basis": "invalid"}, 400)
        self.post(self.owner, "/api/settings", {"delivery_local_miles": "1", "delivery_extra_mile_fee": "2",
                                               "delivery_mileage_basis": "round_trip"})
        self.assertEqual(self.get(manager, "/api/location/settings")["delivery_mileage_basis"]["value"], "round_trip")
        self.post(manager, "/api/location/settings", {"delivery_distance_enabled": "1", "delivery_mileage_basis": "one_way"})
        self.post(manager,"/api/staff/location",{"location_id":self.branch})
        self.post(manager, "/api/location/settings", {"delivery_mileage_basis": "invalid"}, 400)
        self.post(manager,"/api/location/settings",{"shop_addr1":"24 West Main St","shop_addr2":"Example, SC 29115",
                  "delivery_distance_enabled":"1"})
        destination = "20 Recipient Street, Example, SC 29115"
        with patch.object(self.main.delivery_routing,"driving_distances",return_value=(1000,1100)) as route:
            quote = self.post(manager,"/api/delivery/quote",{"address":destination})
            self.assertIn("24 West Main St",route.call_args.args[1])
        self.assertEqual((quote["mileage_basis"], quote["charge"]), ("round_trip", 12))
        self.post(manager,"/api/staff/location",{"location_id":1})
        payload = {"payment_method": "cash", "items":[{"name":"Fixture bouquet","price":35}],"order_type":"Phone / Delivery",
                   "shipping_address":destination,"delivery_route_quote":quote["token"]}
        self.post(manager,"/api/orders",payload,400)
        with patch.object(self.main.delivery_routing,"driving_distances",return_value=(1000,1100)):
            quote = self.post(manager,"/api/delivery/quote",{"address":destination})
        self.assertEqual((quote["mileage_basis"], quote["charge"]), ("one_way", 10))
        order = self.post(manager, "/api/orders", {**payload, "delivery_route_quote":quote["token"],
                          "delivery_date":"2026-11-13", "estimated_round_trip_miles":99, "delivery_charge": 0})
        eid = order["entity_id"]
        self.assertEqual(quote["round_trip_miles"], 1.30)
        self.assertEqual(self.get(manager, f"/api/order/{eid}")["delivery_charge"], 10)
        self.assertEqual(self.get(manager, "/api/reports/mileage")["rows"], [{
            "entity_id":eid, "increment_id":order["increment_id"], "delivery_date":"2026-11-13",
            "estimated_round_trip_miles":1.30, "actual_miles":None, "reported_by":None}])
        self.assertEqual(self.get(manager, "/api/reports/mileage?to=2026-11-12")["rows"], [])
        self.get(manager, "/api/reports/mileage?from=2026-11-14&to=2026-11-13", 400)
        with patch.object(self.main.delivery_routing, "driving_distances", return_value=(3200, 3200)):
            transfer = self.post(manager, f"/api/fulfillment/{eid}/quote", {"location_id":self.branch})
        self.post(manager, f"/api/fulfillment/{eid}/transfer", {"location_id":self.branch,
                  "reason":"Closer to recipient.", "confirmed":True, "token":transfer["token"]})
        self.assertEqual(self.get(manager, "/api/reports/mileage")["rows"], [])
        self.post(manager, "/api/staff/location", {"location_id":self.branch})
        self.assertEqual(self.get(manager, "/api/reports/mileage")["rows"][0]["estimated_round_trip_miles"], 3.98)
        self.post(manager, "/api/staff/location", {"location_id":1})
        self.post(manager, f"/api/order/{eid}/correct", {"field":"shipping_addr_raw", "value":"21 Recipient Street"})
        self.post(manager, "/api/staff/location", {"location_id":self.branch})
        self.assertIsNone(self.get(manager, "/api/reports/mileage")["rows"][0]["estimated_round_trip_miles"])
        with self.main.get_rw() as con:
            con.execute("UPDATE orders SET status='canceled' WHERE entity_id=?", (eid,))
            con.executemany("""INSERT INTO orders(entity_id,increment_id,delivery_date_disp,order_type,is_draft,fulfillment_location_id)
                VALUES(?,?,'11/13/2026',?,?,?)""", ((eid+1, '600', 'Phone / Pickup', 0, self.branch),
                (eid+2, '601', 'Phone / Delivery', 1, self.branch), (eid+3, '602', 'Phone / Delivery', 0, self.branch)))
        rows = self.get(manager, "/api/reports/mileage?from=2026-11-13&pageSize=1")
        self.assertEqual(rows["total"], 1)
        self.assertEqual(rows["rows"][0]["entity_id"], eid+3)
        self.assertEqual(self.get(manager, "/api/reports/mileage?page=2&pageSize=1")["rows"], [])

        with patch.object(self.main.delivery_routing, "driving_distances", return_value=(1000, 1100)):
            west_quote = self.post(manager, "/api/delivery/quote", {"address": destination})
        west_order = self.post(manager, "/api/orders", {**payload, "delivery_route_quote": west_quote["token"],
                                                      "delivery_charge": 0})
        self.assertEqual(self.get(manager, f"/api/order/{west_order['entity_id']}")["delivery_charge"], 12)
