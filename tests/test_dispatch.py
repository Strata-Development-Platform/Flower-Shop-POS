import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import test_locations
from app import dispatch


class DispatchTest(unittest.TestCase):
    day = "2026-12-07"
    api = "/api/dispatch/routes"
    phone = "/delivery-log/api"

    def setUp(self):
        f = test_locations.LocationTest("runTest")
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f = f
        self.owner = f.owner
        self.pos = f.main
        self.post = f.post
        self.get = f.get
        with self.pos.get_rw() as db:
            for eid, address in [
                (2, "10 Rose Street, Orangeburg SC 29115"),
                (3, "10 Rose Street, Orangeburg SC 29115"),
                (4, "21 Pine St, Cope SC 29038"),
            ]:
                db.execute(
                    """INSERT INTO orders(entity_id,increment_id,detail_status,delivery_date,shipping_addr_raw,order_type)
                    VALUES(?,?,'Ready for Delivery',?,?,'Phone / Delivery')""",
                    (eid, str(500 + eid), self.day, address),
                )
        self.a, self.aid = self.driver("Alice", 1)
        self.b, self.bid = self.driver("Brenda", 1)

    def driver(self, name, loc):
        _, uid, _ = self.f.add_staff(name, [(loc, "driver")])
        code = name + "Code123"
        self.assertEqual(
            self.owner.put("/api/admin/delivery-log/codes/" + str(uid), json={"code": code}).status_code,
            200,
        )
        client = self.f.client()
        self.post(client, self.phone + "/session", {"code": code})
        return client, uid

    def board(self):
        return self.get(self.owner, self.api + "?date=" + self.day)

    def change(self, action, status=200, **kw):
        return self.post(
            self.owner,
            self.api,
            dict(day=self.day, revision=self.board()["revision"], action=action, **kw),
            status,
        )

    def stops(self, client):
        return self.get(client, self.phone + "/stops?date=" + self.day)

    def create(self):
        self.change("save", plans=[dict(name="Town", ids=[3, 2])])
        rid = self.board()["routes"][0]["id"]
        self.change("publish", route=rid)
        return rid

    def act(self, client, action, status=200, **kw):
        r = self.stops(client)["routes"][0]
        return self.post(
            client,
            self.phone + "/routes",
            dict(route=r["id"], revision=r["revision"], action=action, **kw),
            status,
        )

    def test_shared_driver_lists_move_remove_and_proof(self):
        self.change("create_list", name="Town")
        self.change("create_list", name="County")
        self.change("create_list", 409, name=" town ")
        town, county = [entry["id"] for entry in self.stops(self.a)["lists"]]
        self.change("move_to_list", id=2, route=town)
        self.change("move_to_list", id=2, route=None)
        self.assertNotIn("route", next(row for row in self.stops(self.b)["rows"] if row["entity_id"] == 2))
        self.change("move_to_list", id=2, route=town)
        self.change("move_to_list", id=2, route=county)
        self.assertEqual([r["items"] for r in self.board()["routes"]], [[], [2]])
        self.change("strict", value=True)
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET detail_status='In Progress' WHERE entity_id=2")
        self.assertEqual(self.stops(self.b)["rows"][0]["route"], county)
        outsider, _ = self.driver("Elsewhere", 2)
        self.assertFalse(self.stops(outsider)["lists"])
        self.assertFalse(self.get(self.b, self.phone + "/stops?date=2026-12-08")["lists"])
        key = self.f.share_driver_location(self.b)
        endpoint = self.phone + "/stops/2/delivered"
        self.post(self.b, endpoint, dict(route=town, date=self.day, location_share_key=key), 409)
        self.post(self.b, endpoint, dict(route=county, date=self.day, location_share_key=key))
        completed = next(row for row in self.stops(self.a)["rows"] if row["entity_id"] == 2)
        self.assertEqual((completed["outcome"], completed["list_id"]), ("delivered", county))
        self.change("move_to_list", 409, id=2, route=town)

    def test_claim_race_start_proof_and_failed_attempt(self):
        rid = self.create()
        r = self.stops(self.a)["routes"][0]
        self.assertEqual(r["stops"], 1)
        self.assertEqual([x["entity_id"] for x in self.stops(self.a)["rows"]], [3, 2, 4])

        def claim(c):
            return c.post(
                self.phone + "/routes", json=dict(route=rid, revision=r["revision"], action="claim")
            ).status_code

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(claim, [self.a, self.b]))
        self.assertEqual(sorted(outcomes), [200, 409])
        winner, other = (self.a, self.b) if outcomes[0] == 200 else (self.b, self.a)
        self.assertEqual([x["entity_id"] for x in self.stops(winner)["rows"]][:2], [3, 2])
        endpoint = self.phone + "/stops/3/delivered"
        self.assertTrue(self.post(winner, endpoint, {"route": rid}, 409)["location_required"])
        self.act(winner, "start")
        self.post(other, endpoint, {"route": rid}, 409)
        self.assertEqual(
            next(x for x in self.board()["rows"] if x["id"] == 2)["status"], "out for delivery"
        )
        key = self.f.share_driver_location(winner)
        self.post(winner, endpoint, dict(route=rid, date=self.day, location_share_key=key))
        self.act(winner, "attempt", id=2, reason="Office closed")
        board = self.board()
        self.assertEqual(board["routes"][0]["state"], "closed")
        self.assertEqual(board["attempts"][0]["reason"], "Office closed")
        self.assertEqual(next(x for x in board["rows"] if x["id"] == 2)["status"], "ready for delivery")
        self.assertTrue(next(x for x in board["rows"] if x["id"] == 3)["done"])

    def test_paper_ticket_stays_pending_until_driver_collects_proof(self):
        import base64
        from io import BytesIO
        from uuid import uuid4
        from PIL import Image

        url = self.phone + "/paper-stops"
        history = "/api/delivery-history?calendar=true&date=" + self.day
        entry = dict(request_key=uuid4().hex, date=self.day, location_id=1, destination="Taylor",
                     address="12 Paper Street", ticket_reference="PT-42", time="11:30")
        self.assertIn("Add a Paper Ticket Delivery", self.a.get("/delivery-log").text)
        self.f.share_driver_location(self.a)
        original = self.board()
        queued = self.post(self.a, url, entry)
        self.assertEqual(self.post(self.a, url, entry), queued)
        board = self.board()
        self.assertEqual(board["revision"], original["revision"])
        self.assertEqual(board["rows"], original["rows"])
        self.assertEqual(len(board["paper"]), 1)
        self.assertEqual(self.get(self.owner, history)["rows"], [])
        self.assertNotIn(self.day, self.get(self.owner, history)["days"])
        for client in (self.a, self.b):
            stops = [r for r in self.stops(client)["rows"] if r.get("paper_stop_id")]
            self.assertEqual(stops, board["paper"])
            self.assertEqual(stops[0]["outcome"], "pending")
            self.assertEqual(stops[0]["scheduled_time"], "11:30")
            self.assertEqual(stops[0]["recipient"], "Taylor")
        with self.pos.get_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delivery_log_delivery_locations").fetchone()[0], 0)
        finish = f"{url}/{queued['paper_stop_id']}/delivered"
        self.assertTrue(self.post(self.b, finish, {"date": self.day}, 409)["location_required"])
        self.post(self.b, finish, {"date": self.day, "without_location": True, "photo": "bad"}, 400)
        self.assertEqual(self.board()["paper"], board["paper"])
        key = self.f.share_driver_location(self.b)
        image = BytesIO()
        Image.new("RGB", (12, 10), "green").save(image, format="PNG")
        proof = base64.b64encode(image.getvalue()).decode()
        payload = dict(date=self.day, location_share_key=key, photo=proof, signature=proof,
                       recipient="Received by Lee", note="Front desk", actual_miles=4)
        record = self.post(self.b, finish, payload)["id"]
        self.assertTrue(self.post(self.a, finish, {"date": self.day, "without_location": True})["already_delivered"])
        self.assertEqual(self.post(self.a, url, entry), queued)
        self.assertEqual([x["outcome"] for x in self.board()["paper"]], ["delivered"])
        self.assertFalse(any(r.get("paper_stop_id") for r in self.stops(self.b)["rows"]))
        saved = self.get(self.owner, history)
        self.assertEqual(saved["days"][self.day], 1)
        self.assertEqual(saved["rows"][0]["record_id"], record)
        self.assertEqual(saved["rows"][0]["ticket_reference"], "PT-42")
        self.assertEqual(saved["rows"][0]["driver_id"], self.bid)
        self.assertEqual(saved["rows"][0]["recipient"], "Received by Lee")
        for kind in ("photo", "signature"):
            self.assertEqual(self.b.get(f"{self.phone}/proof/paper/{record}/{kind}").status_code, 200)
        report = self.owner.get(f"/api/delivery-history/report/paper/{record}")
        self.assertIn("33.490000", report.text)
        self.assertIn("Front desk", report.text)
        with self.pos.get_db() as db:
            self.assertEqual(db.execute("SELECT created_by FROM delivery_log_paper WHERE id=?", (record,)).fetchone()[0], self.aid)
            self.assertEqual(db.execute("SELECT driver_id FROM delivery_log_delivery_locations WHERE paper_id=?", (record,)).fetchone()[0], self.bid)

    def test_paper_stop_store_date_and_concurrent_completion(self):
        from uuid import uuid4

        url = self.phone + "/paper-stops"
        other, _ = self.driver("West", self.f.branch)
        entry = dict(request_key=uuid4().hex, date=self.day, location_id=1, destination="Hospital")
        self.post(self.f.client(), url, entry, 401)
        self.post(other, url, entry, 403)
        self.post(self.a, url, dict(entry, destination="  "), 400)
        self.post(self.a, url, dict(entry, time="30:00"), 400)
        key = self.post(self.a, url, entry)["paper_stop_id"]
        self.assertFalse(any(r.get("paper_stop_id") for r in self.stops(other)["rows"]))
        self.assertEqual(self.get(self.owner, self.api + f"?date={self.day}&location={self.f.branch}")["paper"], [])
        future = dict(entry, request_key=uuid4().hex, date="2099-02-28")
        future_key = self.post(self.a, url, future)["paper_stop_id"]
        self.assertEqual([r["paper_stop_id"] for r in self.board()["paper"]], [key])
        self.assertEqual(self.get(self.a, self.phone + "/stops?date=2099-02-28")["rows"][-1]["paper_stop_id"], future_key)
        self.post(self.a, f"{url}/{future_key}/delivered", dict(date=future["date"], without_location=True), 409)
        finish = f"{url}/{key}/delivered"
        body = dict(date=self.day, without_location=True)
        self.post(other, finish, body, 404)
        self.post(self.a, finish, dict(body, date="2020-01-01"), 409)
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda phone: self.post(phone, finish, body), [self.a, self.b]))
        self.assertEqual(sum(bool(x.get("already_delivered")) for x in results), 1)
        self.assertEqual(len(self.board()["paper"]), 1)
        self.assertEqual(self.board()["paper"][0]["outcome"], "delivered")
        self.assertFalse(next(x for x in self.stops(self.a)["rows"] if x.get("paper_id"))["has_signature"])
        with self.pos.get_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delivery_log_delivery_locations").fetchone()[0], 0)

    def test_driver_confirms_missing_gps_without_copying_last_position(self):
        import base64
        from io import BytesIO
        from uuid import uuid4
        from PIL import Image

        key = self.f.share_driver_location(self.a)
        endpoint = self.phone + "/stops/2/delivered"
        self.post(self.a, endpoint, {"without_location": "true"}, 409)
        self.post(self.a, endpoint, {"without_location": True, "location_share_key": key}, 400)
        self.post(self.a, endpoint, {"without_location": True, "route": 999}, 409)
        self.post(self.a, endpoint, {"without_location": True, "photo": "invalid"}, 400)
        data = dict(without_location=True, note="Front desk")
        self.post(self.a, endpoint, data)
        self.assertTrue(self.post(self.a, endpoint, data)["already_delivered"])
        self.assertTrue(next(row for row in self.board()["rows"] if row["id"] == 2)["done"])
        paper = dict(data, request_key=uuid4().hex, date="2020-02-28", location_id=1, destination="Office")
        created = self.post(self.a, self.phone + "/paper", paper)
        self.assertEqual(self.post(self.a, self.phone + "/paper", paper), created)
        image = BytesIO()
        Image.new("RGB", (10, 10)).save(image, format="PNG")
        proof = dict(without_location=True, photo=base64.b64encode(image.getvalue()).decode())
        self.post(self.b, self.phone + "/proof/order/2", proof, 404)
        self.post(self.a, self.phone + "/proof/order/2", proof)
        with self.pos.get_db() as db:
            saved = db.execute("SELECT note,photo FROM delivery_log_proof WHERE entity_id=2").fetchone()
            self.assertEqual(saved[0], "Front desk")
            self.assertTrue(saved[1])
            self.assertFalse(db.execute("SELECT 1 FROM delivery_log_delivery_locations WHERE entity_id=2 OR paper_id=?",
                                        (created["id"],)).fetchone())

    def test_driver_logs_one_stop_without_waiting_for_florist_or_starting_route(self):
        self.change("save", plans=[dict(name="Town", ids=[3, 2])])
        rid = self.board()["routes"][0]["id"]
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET detail_status='In Progress' WHERE entity_id=2")
        stop = next(row for row in self.stops(self.a)["rows"] if row["entity_id"] == 2)
        self.assertFalse(stop["ready"])
        self.assertFalse(stop["started"])
        self.assertFalse(self.get(self.a, self.phone + "/stops?date=2026-12-06")["rows"])
        key = self.f.share_driver_location(self.a)
        proof = dict(route=rid, date=self.day, location_share_key=key)
        endpoint = self.phone + "/stops/2/delivered"
        self.post(self.a, endpoint, dict(proof, date="2026-12-06"), 409)
        self.post(self.a, endpoint, proof)
        self.assertTrue(self.post(self.a, endpoint, proof)["already_delivered"])
        board = self.board()
        self.assertEqual(board["routes"][0]["state"], "draft")
        self.assertFalse(next(row for row in board["rows"] if row["id"] == 3)["done"])

        self.change("publish", route=rid)
        self.act(self.a, "claim")
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET detail_status='Processing' WHERE entity_id=3")
        self.assertIn(3, [row["entity_id"] for row in self.stops(self.a)["rows"]])
        self.post(self.b, self.phone + "/stops/3/delivered", proof, 409)
        self.post(self.a, self.phone + "/stops/3/delivered", proof)
        self.assertEqual(self.board()["routes"][0]["state"], "closed")

    def test_plan_before_ready_then_release_without_rebuilding(self):
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET detail_status='In Progress' WHERE entity_id=2")
            db.execute("UPDATE orders SET detail_status='Ready-to-Go' WHERE entity_id=3")
        rows = {r["id"]: r for r in self.board()["rows"]}
        self.assertFalse(rows[2]["ready"])
        self.assertTrue(rows[3]["ready"])
        self.assertFalse(next(r for r in self.stops(self.a)["rows"] if r["entity_id"] == 2)["ready"])
        plans = self.change("suggest", ids=[2, 3, 4], count=2, depart="09:00", roads=False)["plans"]
        self.assertEqual(len(plans), 2)
        self.change("save", plans=[dict(name=f"Run {i}", ids=p["ids"]) for i, p in enumerate(plans)])
        route = next(r for r in self.board()["routes"] if 2 in r["items"])
        self.assertIn(3, route["items"])
        rid = route["id"]
        self.change("publish", 409, route=rid)
        self.change("assign", 409, route=rid, driver=self.aid)
        self.assertFalse(self.stops(self.a)["routes"])
        self.change("ready", id=2)
        self.assertEqual(next(r for r in self.board()["rows"] if r["id"] == 2)["route"], rid)
        self.change("publish", route=rid)
        self.act(self.a, "claim")
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET detail_status='In Progress' WHERE entity_id=3")
        self.act(self.a, "start", 409)
        self.change("ready", id=3)
        self.act(self.a, "start")
        self.assertTrue(all(r["out_for_delivery"] for r in self.stops(self.a)["rows"] if r.get("route") == rid))

    def test_calendar_and_board_keep_legacy_days_and_earlier_ready_stops(self):
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET delivery_date=NULL,delivery_date_disp='12/07/2026' WHERE entity_id=2")
            db.execute("UPDATE orders SET delivery_date='2026-12-07 00:00:00' WHERE entity_id=3")
            db.execute("UPDATE orders SET delivery_date='2026-11-30' WHERE entity_id=4")
            db.execute("""INSERT INTO orders(entity_id,increment_id,detail_status,delivery_date,shipping_addr_raw,order_type)
                          VALUES(5,'505','Processing','2026-12-08T02:00:00Z','5 Main St','Phone / Delivery')""")
        daily = self.get(self.owner, "/api/deliveries?date=" + self.day)
        self.assertEqual([r["entity_id"] for r in daily["rows"]], [2, 3])
        calendar = self.get(self.owner, "/api/deliveries/summary?year=2026&month=12")
        self.assertEqual([(r["d"], r["n"]) for r in calendar["days"]], [(self.day, 2), ("2026-12-08", 1)])
        # The board uses local shop time for offset timestamps, and carries earlier ready stops.
        self.assertEqual({r["id"] for r in self.board()["rows"]}, {2, 3, 4, 5})

    def test_daily_scope_and_production_permission(self):
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET detail_status='Processing',shipping_addr_raw=NULL WHERE entity_id=2")
            db.execute("UPDATE orders SET detail_status='Processing',delivery_date='2026-12-06' WHERE entity_id=3")
            db.execute("UPDATE orders SET detail_status='Cancelled' WHERE entity_id=4")
        self.assertEqual([r["id"] for r in self.board()["rows"]], [2])
        self.change("suggest", 409, ids=[2], count=1, depart="09:00")
        dispatcher, _, _ = self.f.add_staff("dispatchonly", [(1, "dispatcher")])
        self.post(dispatcher, self.api, dict(day=self.day, revision=self.board()["revision"],
                                           action="ready", id=2), 409)
        self.assertFalse(self.board()["rows"][0]["ready"])

    def test_all_locations_plan_independently_by_fulfillment_shop(self):
        west = self.f.branch
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET selling_location_id=1,fulfillment_location_id=? WHERE entity_id=4", (west,))
            db.execute("UPDATE orders SET selling_location_id=?,fulfillment_location_id=1 WHERE entity_id=3", (west,))
            db.execute("""UPDATE locations SET settings='{"shop_addr1":"55 West St","shop_addr2":"West Point, VA 23181"}'
                          WHERE id=?""", (west,))
        url = self.api + "?date=" + self.day + "&location="
        dispatcher, _, _ = self.f.add_staff("eastdispatch", [(1,"dispatcher")])
        self.get(dispatcher, url + str(west), 403)
        admin, _, _ = self.f.add_staff("bothshops", [], "admin")
        self.post(admin, "/api/staff/location", {"location_id": 1})
        self.assertEqual(self.get(admin,url+str(west))["origin"],"55 West St, West Point, VA 23181")
        self.assertEqual(self.get(admin,"/api/staff/session")["location"],1)
        east_list = self.get(self.owner, url + "1")
        west_list = self.get(self.owner, url + str(west))
        self.assertEqual({r["id"] for r in east_list["rows"]}, {2, 3})
        self.assertEqual([r["id"] for r in west_list["rows"]], [4])
        self.assertFalse(west_list["drivers"])
        self.assertTrue(east_list["drivers"])
        body = dict(day=self.day, revision=west_list["revision"], location=west, action="save")
        self.post(self.owner, self.api, dict(body, plans=[dict(name="Mixed", ids=[2, 4])]), 409)
        self.post(self.owner, self.api, dict(body, plans=[dict(name="West", ids=[4])]))
        self.assertFalse(self.get(self.owner, url + "1")["routes"])
        west_list = self.get(self.owner, url + str(west))
        route = west_list["routes"][0]
        self.assertEqual(route["items"], [4])
        request = dict(day=self.day,revision=west_list["revision"],location=west,action="map",route=route["id"])
        self.post(dispatcher,self.api,request,403)
        self.assertEqual(self.post(admin,self.api,request)["origin"],"55 West St, West Point, VA 23181")
        self.assertIn("10 Shop Lane",east_list["origin"])
        self.post(self.owner,"/api/staff/location",{"location_id":None})
        self.assertEqual(self.get(self.owner,url+str(west))["routes"][0]["items"],[4])

    def test_missing_fulfillment_uses_selling_store_without_borrowing_main_address(self):
        west = self.f.branch
        phone, _ = self.driver("WestDriver",west)
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET selling_location_id=?,fulfillment_location_id=NULL WHERE entity_id=4",(west,))
        url = self.api+"?date="+self.day+"&location="+str(west)
        west_list = self.get(self.owner,url)
        self.assertEqual([row["id"] for row in west_list["rows"]],[4])
        self.assertIsNone(west_list["origin"])
        self.assertNotIn(4,[row["id"] for row in self.board()["rows"]])
        with self.pos.get_rw() as db:
            db.execute("""UPDATE locations SET settings='{"shop_addr1":"55 West St","shop_addr2":"West Point, VA 23181"}'
                          WHERE id=?""",(west,))
        stop = next(row for row in self.stops(phone)["rows"] if row["entity_id"]==4)
        self.assertEqual(stop["directions_origin"],"55 West St, West Point, VA 23181")
        self.post(self.owner,"/api/staff/location",{"location_id":west})
        ticket = self.get(self.owner,"/api/order/4")
        self.assertEqual(ticket["fulfillment_location_id"],west)
        self.assertEqual(ticket["directions_origin"],stop["directions_origin"])

    def test_refinement_moves_stops_between_runs_and_preserves_deadlines(self):
        def evaluate(run):
            # Two neighborhoods with an expensive crossing and a deadline at stop 3.
            crossings = sum(a % 2 != b % 2 for a, b in zip(run, run[1:]))
            return int(3 in run and run[0] != 3), len(run) * 5 + 30 * crossings, crossings, [], []
        runs = dispatch.improve_runs([[1, 2], [3, 4]], evaluate)
        self.assertEqual({frozenset(r) for r in runs}, {frozenset([1, 3]), frozenset([2, 4])})
        self.assertTrue(any(r[0] == 3 for r in runs))

    def test_scope_and_changed_ticket(self):
        rid = self.create()
        outsider, _ = self.driver("Other", self.f.branch)
        self.assertFalse(self.stops(outsider)["routes"])
        self.post(outsider, self.phone + "/routes", dict(action="claim", route=rid, revision=2), 409)
        self.act(self.a, "claim")
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET shipping_addr_raw='Different address' WHERE entity_id=2")
        self.assertTrue(self.stops(self.a)["routes"][0]["blocked"])
        self.act(self.a, "start", 409)
        self.act(self.a, "release")
        self.change("withdraw", route=rid)
        self.change("return", route=rid, id=2)
        self.change("assign", route=rid, driver=self.bid)
        self.act(self.b, "start")

    def test_split_merge_and_rollback(self):
        self.change("strict", value=True)
        self.assertFalse(self.stops(self.a)["rows"])
        self.change("save", 409, plans=[dict(name="A", ids=[2]), dict(name="B", ids=[2])])
        self.assertFalse(self.board()["routes"])
        self.change("save", plans=[dict(name="A", ids=[2, 3, 4])])
        self.change("save", plans=[dict(name="B", ids=[4])])
        a, b = self.board()["routes"]
        self.assertEqual(a["items"], [2, 3])
        self.change("save", plans=[dict(name="A", route=a["id"], ids=[4, 3, 2])])
        a, b = self.board()["routes"]
        self.assertEqual(a["items"], [4, 3, 2])
        self.assertEqual(b["state"], "closed")

    def test_imported_hand_delivery_today_dispatch_and_upgrade(self):
        # Nine hand deliveries and three suffix-only pickups from a mixed import.
        with self.pos.get_rw() as db:
            db.execute("DELETE FROM orders WHERE entity_id BETWEEN 2 AND 4")
            for eid, suffix in enumerate(
                ["", "HA", "", "Web", "", "", "HA", "FSN-In", "", "PU-HA", "PU-COD", "PU-COD"], 2
            ):
                db.execute(
                    """INSERT INTO orders(entity_id,increment_id,channel_suffix,order_type,shipping_information,
                    detail_status,delivery_date,shipping_addr_raw,grand_total)
                    VALUES(?,?,?,NULL,'Hand Delivery - Hand Delivery',?,?, '12 Main St',42)""",
                    (eid, str(500 + eid), suffix, "Ready for Delivery" if eid == 2 else "processing", self.day),
                )
        schedule = "/api/deliveries?date=" + self.day
        for _ in range(2):
            rows = self.get(self.owner, schedule + "&all=1&scope=sales")["rows"]
            self.assertEqual(len(rows), 12)
            self.assertEqual(sum(r["order_type"] == "Imported / Delivery" for r in rows), 9)
            self.assertEqual(len(self.get(self.owner, schedule)["rows"]), 9)
            self.assertIn("Imported / Delivery", self.get(self.owner, "/api/filters")["types"])
            filtered = self.get(self.owner, "/api/orders?type=Imported%20%2F%20Delivery")
            self.assertEqual(len(filtered["rows"]), 9)
            self.assertEqual(self.get(self.owner, "/api/order/2")["order_type"], "Imported / Delivery")
            master = self.board()["rows"]
            self.assertEqual(len(master), 9)
            self.assertEqual([r["id"] for r in master if r["ready"]], [2])
            self.assertIn(2, [r["entity_id"] for r in self.stops(self.a)["rows"]])
            with self.pos.get_rw() as db:
                self.pos.db_schema.initialize(db)
        with self.pos.get_db() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM audit_log WHERE actor='legacy fulfillment repair' AND old IS NULL"
            ).fetchone()[0], 9)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM orders WHERE entity_id>1 AND grand_total=42"
            ).fetchone()[0], 12)
        self.change("save", plans=[dict(name="Imported", ids=[2])])
        self.change("publish", route=self.board()["routes"][0]["id"])
        self.act(self.a, "claim")
        self.act(self.a, "start")
        self.assertEqual(self.get(self.owner, "/api/order/2")["detail_status"], "Out for Delivery")

    def test_repair_requires_explicit_shipping_and_preserves_conflicting_types(self):
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET order_type=' Unspecified ',shipping_information=' hand DELIVERY ' WHERE entity_id=2")
            db.execute("UPDATE orders SET order_type=NULL,shipping_information='Residential' WHERE entity_id=3")
            db.execute("UPDATE orders SET order_type='Phone / Taken',shipping_information='Hand Delivery' WHERE entity_id=4")
            for eid, suffix, ref, pickup in [
                (5, "Wire Out-HA", "505", None), (6, "", "506-Wire-Out", None),
                (7, "", "507-PU-COD", None), (8, "", "508", "13:30"),
            ]:
                db.execute("""INSERT INTO orders(entity_id,channel_suffix,increment_id,pickup_time,shipping_information)
                    VALUES(?,?,?,?,'Hand Delivery')""", (eid, suffix, ref, pickup))
            self.pos.order_intake.repair_hand_deliveries(db)
            types = dict(db.execute("SELECT entity_id,order_type FROM orders WHERE entity_id>=2"))
            self.assertEqual(types, {2: "Imported / Delivery", 3: None, 4: "Phone / Taken",
                                     5: None, 6: None, 7: None, 8: None})

    def test_map_optimizes_open_trip_without_changing_manifest(self):
        self.change("save", plans=[dict(name="Town", ids=[2, 3, 4])])
        rid = self.board()["routes"][0]["id"]
        # Pine first is faster when ending at the final stop. Returning to the shop
        # would favor Rose first because the trip back from Rose is much longer.
        matrix = {(0,1):(15,100), (0,2):(2,100), (1,2):(5,100), (2,1):(5,100),
                  (1,0):(45,100), (2,0):(2,100)}
        with patch.object(self.pos, "google_api_key", return_value="fixture"), patch.object(
            dispatch, "road_matrix", return_value=matrix
        ) as roads:
            result = self.change("map", route=rid)
            self.assertEqual(len(roads.call_args.args[1]), 3)
            self.assertIn("Pine", result["stops"][0])
            self.assertIn("Rose", result["stops"][1])
            self.assertEqual(result["saved"], result["stops"][::-1])
            self.assertEqual(self.board()["routes"][0]["items"], [2,3,4])
        with patch.object(self.pos, "google_api_key", return_value=None):
            fallback = self.change("map", route=rid)
            self.assertEqual(set(fallback["stops"]),set(result["stops"]))
            self.assertIn("area",fallback["note"])
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET shipping_addr_raw='Changed' WHERE entity_id=4")
        self.change("map",409,route=rid)

    def test_driver_map_requires_claim_and_omits_finished_stops(self):
        self.change("save", plans=[dict(name="Town", ids=[2,4])])
        rid = self.board()["routes"][0]["id"]
        self.change("publish",route=rid)
        self.act(self.b,"map",409)
        self.act(self.a,"claim")
        route = self.stops(self.a)["routes"][0]
        self.post(self.b,self.phone+"/routes",dict(action="map",route=rid,revision=route["revision"]),409)
        with patch.object(self.pos,"google_api_key",return_value=None):
            self.assertEqual(len(self.act(self.a,"map")["stops"]),2)
        self.act(self.a,"start")
        with self.pos.get_rw() as db:
            db.execute("UPDATE dispatch_items SET done=1 WHERE entity_id=2")
        result = self.act(self.a,"map")
        self.assertIsNone(result["origin"])
        self.assertEqual(len(result["stops"]),1)
        self.assertIn("Pine",result["stops"][0])

    def test_suggestions_and_exclusions(self):
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET channel_suffix='PU' WHERE entity_id=4")
        self.assertEqual([x["id"] for x in self.board()["rows"]], [2, 3])
        result = self.change("suggest", ids=[2, 3], count=2, depart="09:00", roads=False)
        self.assertEqual(result["plans"][0]["ids"], [2, 3])
        self.assertIsNone(result["plans"][0]["miles"])
        self.assertFalse(self.board()["routes"])

    def test_windows_road_estimates_and_stale_edits(self):
        old = self.board()["revision"]
        self.change("window", id=2, earliest="09:30", deadline="09:45", service=15)
        self.post(self.owner, self.api, dict(action="strict", value=True, day=self.day, revision=old), 409)
        self.change("window", 409, id=3, earliest="10:30", deadline="09:45", service=10)
        matrix = {(0, 1): (10, 1609), (1, 0): (10, 1609)}
        with patch.object(self.pos, "google_api_key", return_value="fixture"), patch.object(
            dispatch, "road_matrix", return_value=matrix
        ):
            plan = self.change("suggest", ids=[2, 3], count=1, depart="09:00", roads=True)["plans"][0]
            self.assertEqual(plan["eta"]["2"], "09:30")
            self.assertEqual(plan["minutes"], 55)
            self.assertEqual(plan["miles"], 2)
            self.assertFalse(plan["late"])
            late = self.change("suggest", ids=[2, 3], count=1, depart="10:00", roads=True)["plans"][0]
            self.assertEqual(late["late"], ["502"])

    def test_legacy_assignment_blocked_and_permission_required(self):
        rid = self.create()
        clerk, _, _ = self.f.add_staff("salesclerk", [(1, "sales")])
        self.get(clerk, self.api + "?date=" + self.day, 403)
        self.post(clerk, self.api, {}, 403)
        self.post(self.owner, "/api/dispatch/2/driver", {"driver_id": self.bid}, 409)
        self.act(self.a, "claim")
        self.change("return", route=rid, id=2)
        self.assertEqual(self.stops(self.a)["routes"][0]["tickets"], 1)

    def test_today_respects_dispatch_permission_and_finishes_the_entire_route(self):
        clerk, _, _ = self.f.add_staff("counter-sales", [(1, "sales")])
        schedule = f"/api/deliveries?date={self.day}&all=1&scope=sales"
        def selectable(client):
            return [row for row in self.get(client, schedule)["rows"] if row.get("can_mark_delivered")]
        self.create()
        self.assertEqual([r["entity_id"] for r in selectable(clerk)], [4])
        rows = [row for row in selectable(self.owner) if row["entity_id"] in (2, 3)]
        body = {"orders": [{k: r[k] for k in ("entity_id", "status_revision")} for r in rows],
                "status": "Taken/Delivered", "delivery_day": self.day}
        self.post(clerk, "/api/orders/bulk-status", body, 409)
        self.post(clerk, "/api/orders/bulk-status", {"orders": body["orders"], "order_day": self.day,
                                                    "status": "Taken/Delivered"}, 409)
        routed = [row for row in self.get(clerk, schedule)["rows"] if row["entity_id"] in (2, 3)]
        self.assertTrue(all("status_revision" in row and not row["can_complete"] for row in routed))
        result = self.post(self.owner, "/api/orders/bulk-status", body)
        self.assertEqual(result["updated"], 2)
        self.assertEqual(self.board()["routes"][0]["state"], "closed")
        self.assertEqual([r["entity_id"] for r in selectable(self.owner)], [4])

    def test_cancelled_and_future_tickets_cannot_be_started(self):
        self.create()
        self.act(self.a, "claim")
        with self.pos.get_rw() as db:
            db.execute("UPDATE orders SET detail_status='Cancelled' WHERE entity_id=2")
            db.execute("UPDATE orders SET delivery_date='2026-12-08' WHERE entity_id=3")
        blocked = {r["id"] for r in self.board()["rows"] if r.get("blocked")}
        self.assertEqual(blocked, {2, 3})
        self.act(self.a, "start", 409)
        self.assertTrue(self.stops(self.a)["routes"][0]["blocked"])
        self.assertEqual([r["entity_id"] for r in self.stops(self.a)["rows"]], [4])

    def test_nearby_stops_share_routes(self):
        rows = [
            dict(id=i, address=str(i), time=None, earliest=None, service=5, ticket=str(i))
            for i in range(1, 5)
        ]
        matrix = {
            (i, j): (1 if {i, j} in ({1, 3}, {2, 4}) else 20, 1000)
            for i in range(5)
            for j in range(5)
            if i != j
        }
        with patch.object(self.pos, "google_api_key", return_value="fixture"), patch.object(
            dispatch, "road_matrix", return_value=matrix
        ):
            plans = dispatch.suggest(self.pos, rows, 2, "Shop", "09:00", True)["plans"]
        self.assertEqual({frozenset(p["ids"]) for p in plans}, {frozenset([1, 3]), frozenset([2, 4])})

    def test_driver_acknowledges_dispatch_changes(self):
        rid = self.create()
        self.act(self.a, "claim")
        self.act(self.a, "start")
        self.change("return", route=rid, id=3)
        notice = self.stops(self.a)["notices"][0]
        self.assertFalse(self.stops(self.b)["notices"])
        body = dict(action="ack", id=notice["id"])
        self.post(self.b, self.phone + "/routes", body, 409)
        self.post(self.a, self.phone + "/routes", body)
        self.assertFalse(self.stops(self.a)["notices"])
        self.assertTrue(self.board()["notices"][0]["acknowledged"])

    def test_multiple_available_lists_and_single_active_claim(self):
        self.change("save", plans=[dict(name="Town", ids=[2, 3]), dict(name="Country", ids=[4])])
        for route in self.board()["routes"]:
            self.change("publish", route=route["id"])
        a, b = self.stops(self.a)["routes"]
        self.act(self.a, "claim")
        self.post(
            self.a, self.phone + "/routes", dict(action="claim", route=b["id"], revision=b["revision"]), 409
        )
        self.act(self.b, "claim")
        self.assertEqual([x["entity_id"] for x in self.stops(self.b)["rows"]], [4])

    def test_route_matrix_response_and_partial_failure(self):
        from unittest.mock import MagicMock

        conn = MagicMock()
        conn.getresponse.return_value.status = 200
        conn.getresponse.return_value.read.return_value = b'[{"destinationIndex":1,"duration":"90s","distanceMeters":600,"condition":"ROUTE_EXISTS"},{"originIndex":1,"condition":"ROUTE_NOT_FOUND"}]'
        with patch.object(dispatch, "HTTPSConnection", return_value=conn):
            self.assertEqual(dispatch.road_matrix("key", ["Shop", "Stop"]), {(0, 1): (1.5, 600)})
            conn.close.assert_called_once()
