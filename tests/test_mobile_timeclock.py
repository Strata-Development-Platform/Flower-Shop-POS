import unittest
import json
import time
from unittest.mock import patch

import test_locations
from app import timeclock_location as geo


class MobileClockTest(unittest.TestCase):
    verify = "/timeclock/api/verify"
    punch = "/timeclock/api/punch"
    reset = "/api/timeclock/reset_app_password"
    credentials = {"username": "clock-worker", "password": "separate clock password"}
    staff_credentials = {"username": "clock-worker", "password": "staff permanent password"}
    gps = {"latitude": 33.502351, "longitude": -80.865769, "accuracy": 8.5, "captured": 1794652200}

    def setUp(self):
        self.key = self.enterContext(patch.object(geo, "provider_key", return_value=""))
        f = test_locations.LocationTest("runTest")
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.f, self.post, self.phone, self.other = f, f.post, f.client(), f.client()
        self.worker, self.uid, _ = f.add_staff("clock-worker", [(1, "timeclock_only")])
        schedule = f.post(f.owner, "/api/timeclock/schedule", {
            "name": "Weekly", "employer": "Fixture Florist", "zone": "America/New_York",
            "jurisdiction": "US-SC", "currency": "USD", "frequency": "weekly", "anchor": "2026-11-09",
        })["id"]
        f.post(f.owner, "/api/timeclock/profile", {
            "worker": self.uid, "relationship": "employee", "basis": "hourly", "enabled": True, "schedule": schedule,
        })

    def temporary_staff_password(self):
        with self.f.main.get_rw() as db:
            db.execute("UPDATE staff_accounts SET must_change_password=1 WHERE id=?", (self.uid,))

    def enroll(self):
        setup = self.post(self.phone, self.verify, {"username": "clock-worker", "password": ""})
        self.assertTrue(setup["setup"])
        return {"nonce": setup["nonce"], "username": "clock-worker",
                "new_password": self.credentials["password"], "confirm_password": self.credentials["password"]}

    def test_installable_with_storefront_and_only_over_https(self):
        from fastapi.testclient import TestClient
        with patch.object(self.f.main.storefront, "live_enabled", return_value=True):
            page = self.phone.get("/timeclock")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Verify credentials", page.text)
            self.assertIn("noindex", page.headers["x-robots-tag"])
            self.assertIn("no-store", page.headers["cache-control"])
            manifest = self.f.get(self.phone, "/timeclock/manifest.webmanifest")
            pos = self.f.get(self.phone, "/static/pos.webmanifest")
            self.assertEqual(pos["id"], "/")
            self.assertEqual(pos["start_url"], "/pos")
            self.assertEqual(manifest["id"], "/timeclock")
            self.assertEqual(manifest["start_url"], "/timeclock")
            # An installed POS covering the entire origin can intercept the
            # Clock installer and suppress Chrome's own installation prompt.
            for app, other in ((pos, manifest), (manifest, pos)):
                self.assertTrue(app["start_url"].startswith(app["scope"]))
                self.assertFalse(other["start_url"].startswith(app["scope"]))
            for asset in ("chrome.js", "chrome.css"):
                self.assertIn("/static/timeclock/" + asset, page.text)
                self.assertEqual(self.phone.get("/static/timeclock/" + asset).status_code, 200)
            self.assertEqual(manifest["display"], "standalone")
            for icon in manifest["icons"]:
                self.assertEqual(self.phone.get(icon["src"]).status_code, 200)
            script = self.phone.get("/timeclock/worker.js")
            self.assertEqual(script.headers["service-worker-allowed"], "/timeclock")
            self.assertEqual(self.phone.post(self.verify, json={}, headers={"Origin": "https://other.test"}).status_code, 403)
            self.assertIn("nonce", self.post(self.phone, self.verify, self.staff_credentials))
        http = TestClient(self.f.main.app, base_url="http://pos.example.test", follow_redirects=False)
        self.assertEqual(http.get("/timeclock").status_code, 403)
        self.assertEqual(http.post(self.verify, json={}).status_code, 403)

    def test_permanent_pos_sign_in_uses_current_password_without_creating_a_pos_session(self):
        from app import staff
        with self.f.main.get_rw() as db:
            db.execute("UPDATE staff_accounts SET email='clock@example.test' WHERE id=?", (self.uid,))
        for password in ("", "wrong"):
            denied = self.post(self.phone, self.verify, dict(self.staff_credentials, password=password), 401)
            self.assertNotIn("blank", denied["error"])
        self.post(self.phone, self.verify, dict(self.staff_credentials, new_password="change me"), 401)
        login = dict(self.staff_credentials, username="CLOCK@example.test")
        auth = self.post(self.phone, self.verify, login)
        self.assertNotIn("setup", auth)
        self.assertFalse(self.phone.cookies.get(self.f.main.COOKIE))
        browse = {"nonce":auth["nonce"], "week":auth["week"]["previous"]}
        self.post(self.phone, "/timeclock/api/week", browse)
        with self.f.main.get_rw() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM time_app_credentials WHERE worker=?", (self.uid,)).fetchone())
            db.execute("UPDATE staff_accounts SET password_hash=? WHERE id=?",
                       (staff.PASSWORDS.hash("updated staff password"), self.uid))
        self.post(self.phone, "/timeclock/api/week", browse, 403)
        self.post(self.phone, self.punch, {"nonce":auth["nonce"], "action":"in", "location":1,
                  "request_key":"expired", "gps":dict(self.gps,captured=int(time.time()))}, 403)
        self.post(self.phone, self.verify, login, 401)
        self.assertIn("nonce", self.post(self.phone, self.verify, dict(login, password="updated staff password")))

    def test_new_worker_can_enroll_while_pos_password_remains_temporary(self):
        self.temporary_staff_password()
        self.post(self.phone, self.verify, self.staff_credentials, 401)
        first = self.post(self.phone, self.verify, self.enroll())
        self.post(self.phone, self.punch, {"nonce": first["nonce"], "request_key": "in",
                                           "location": 1, "action": "in", "gps": dict(self.gps, captured=int(time.time()))})
        with self.f.main.get_db() as db:
            self.assertEqual(db.execute("SELECT must_change_password FROM staff_accounts WHERE id=?",
                                        (self.uid,)).fetchone()[0], 1)

    def test_setup_is_scoped_and_cannot_overwrite_password(self):
        self.temporary_staff_password()
        self.post(self.phone, self.verify, {"username": "unknown"}, 401)
        form = self.enroll()
        self.post(self.other, self.verify, form, 403)
        self.post(self.phone, self.verify, dict(form, confirm_password="oops"), 400)
        result = self.post(self.phone, self.verify, form)
        with self.f.main.get_rw() as db:
            db.execute("UPDATE staff_accounts SET must_change_password=0 WHERE id=?", (self.uid,))
        self.assertEqual(result["actions"], ["in"])
        self.assertEqual(len(result["week"]["days"]), 7)
        self.assertFalse(self.phone.cookies.get(self.f.main.COOKIE))
        self.assertFalse(self.f.main.verify_staff_credentials("clock-worker", self.credentials["password"]))
        self.assertTrue(self.f.main.verify_staff_credentials("clock-worker", "staff permanent password"))
        self.post(self.phone, self.verify, {"username": "clock-worker"}, 401)
        self.post(self.phone, self.verify, form, 401)
        self.post(self.phone, self.verify, dict(self.credentials, password="staff permanent password"), 401)
        self.post(self.worker, self.reset, {"worker": self.uid}, 403)
        self.post(self.f.owner, self.reset, {"worker": self.uid})
        self.post(self.phone, self.punch, {"nonce": result["nonce"], "action": "in", "location": 1,
                                           "request_key": "first"}, 403)
        self.post(self.phone, self.verify, self.credentials, 401)
        self.assertIn("nonce", self.post(self.phone, self.verify, self.staff_credentials))

    def test_punches_use_existing_cards_and_only_authorized_locations(self):
        with patch("app.mobile_timeclock.time", return_value=1794652200) as now:
            auth = self.post(self.phone, self.verify, self.staff_credentials)
            data = {"nonce": auth["nonce"], "action": "in", "location": 1, "request_key": "one",
                    "worker": 999, "gps": self.gps}
            self.post(self.other, self.punch, data, 403)
            self.post(self.phone, self.punch, dict(data, location=self.f.branch), 403)
            first = self.post(self.phone, self.punch, data)
            self.assertEqual(self.post(self.phone, self.punch, data), first)
            self.post(self.phone, self.punch, dict(data, action="out"), 403)
            self.post(self.phone, self.punch, dict(data, gps=dict(self.gps, accuracy=50)), 403)
            del data["gps"]
            for offset, action in [(600, "break_unpaid"), (900, "break_end"), (1200, "break_paid"),
                                   (1800, "break_end"), (3600, "out")]:
                now.return_value = 1794652200 + offset
                auth = self.post(self.phone, self.verify, self.staff_credentials)
                self.assertIn(action, auth["actions"])
                payload = dict(data, nonce=auth["nonce"], action=action)
                if action == "out":
                    self.post(self.phone, self.punch, payload, 400)
                    self.post(self.phone, self.punch, dict(payload, gps=self.gps), 400)
                    with self.f.main.get_db() as db:
                        self.assertIsNone(db.execute("SELECT ended FROM time_cards WHERE id=?", (first["card"],)).fetchone()[0])
                    payload["gps"] = dict(self.gps, latitude=33.511, captured=now.return_value)
                saved = self.post(self.phone, self.punch, payload)
                self.assertEqual(self.post(self.phone, self.punch, payload), saved)
            auth = self.post(self.phone, self.verify, self.staff_credentials)
            self.assertEqual(auth["status"], "off")
            self.assertEqual(auth["week"]["paid"], 3300)
            self.assertEqual(auth["week"]["worked"], 2700)
            self.assertEqual(sum(day["worked"] for day in auth["week"]["days"]), 2700)
            self.assertEqual(sum(day["paid"] for day in auth["week"]["days"]), 3300)
            with patch("app.timeclock_api.time", return_value=now.return_value):
                mine = self.f.get(self.worker, "/api/timeclock/mine")
                self.assertEqual(mine["range"]["worked"], auth["week"]["worked"])
                self.assertIn("0.75 h (0h 45m) worked", mine["weekly_grid"])
                self.assertIn("<small>Paid</small><strong>0.92 h</strong><small>0h 55m</small>", mine["weekly_grid"])
                printed = self.worker.get("/api/timeclock/print?view=week")
                self.assertEqual(printed.status_code, 200)
                self.assertIn("Weekly hours worked</dt><dd>0.75 h (0h 45m)", printed.text)
                self.assertIn("Weekly paid hours</dt><dd>0.92 h (0h 55m)", printed.text)
            with self.f.main.get_db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM time_cards WHERE worker=?", (self.uid,)).fetchone()[0], 1)
                stamps = geo.stamps(db, first["card"])
                self.assertEqual(set(stamps), {"in", "out"})
                self.assertEqual(stamps["in"]["latitude"], self.gps["latitude"])
                self.assertEqual(stamps["out"]["latitude"], 33.511)
                self.assertEqual(stamps["out"]["recorded"] - stamps["in"]["recorded"], 3600)
            now.return_value += 91
            self.post(self.phone, self.punch, dict(data, nonce=auth["nonce"]), 403)

    @patch("app.mobile_timeclock.time", return_value=1794652200)
    def test_week_browsing_is_read_only_and_bound_to_the_existing_phone_authorization(self, now):
        self.temporary_staff_password()
        route = "/timeclock/api/week"
        form = self.enroll()
        self.post(self.phone, route, {"nonce": form["nonce"], "week": "2026-11-02"}, 403)
        auth = self.post(self.phone, self.verify, form)
        self.assertIsNone(auth["week"]["next"])
        browse = {"nonce": auth["nonce"], "week": auth["week"]["previous"], "worker": 999}
        self.post(self.other, route, browse, 403)
        self.post(self.phone, route, dict(browse, week="invalid"), 400)
        self.post(self.phone, route, dict(browse, week="2026-11-16"), 400)
        now.return_value += 80
        prior = self.post(self.phone, route, browse)["week"]
        self.assertEqual((prior["start_day"], prior["end_day"]), ("2026-11-02", "2026-11-08"))
        self.assertEqual(len(prior["days"]), 7)
        self.assertEqual(prior["worked"], 0)
        self.assertTrue(all(day["worked"] == 0 for day in prior["days"]))
        self.assertEqual(self.post(self.phone, route, dict(browse, week=prior["next"]))["week"], auth["week"])
        now.return_value += 11
        self.post(self.phone, route, browse, 403)
        auth = self.post(self.phone, self.verify, self.credentials)
        browse["nonce"] = auth["nonce"]
        self.post(self.phone, route, browse)
        self.post(self.phone, self.punch, {"nonce": auth["nonce"], "action": "in", "location": 1,
                                           "request_key": "in", "gps": dict(self.gps, captured=now.return_value)})
        self.post(self.phone, route, browse, 403)
        with self.f.main.get_db() as db:
            starts = db.execute("SELECT started FROM time_cards WHERE worker=?", (self.uid,))
            self.assertEqual([row[0] for row in starts], [now.return_value])

    @patch("app.mobile_timeclock.time", return_value=1794652200)
    def test_clock_in_requires_a_fresh_fix_and_uses_the_nearest_registered_shop(self, now):
        auth = self.post(self.phone, self.verify, self.staff_credentials)
        data = {"nonce": auth["nonce"], "action": "in", "location": 1, "request_key": "gps"}
        for invalid in [None, {}, {"address": "Fake"}, *[dict(self.gps, **change) for change in (
                {"latitude": True}, {"longitude": 181}, {"latitude": -91}, {"accuracy": -1},
                {"captured": 1794652139}, {"captured": 1794652300})]]:
            self.post(self.phone, self.punch, dict(data, gps=invalid), 400)
        with self.f.main.get_db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM time_cards WHERE worker=?", (self.uid,)).fetchone())
        with self.f.main.get_rw() as db:
            db.execute("UPDATE locations SET settings=? WHERE id=1", (json.dumps({
                "shop_addr1":"12 Example St", "shop_addr2":"Orangeburg, SC 29115"}),))
        pin = {"location":1, "address":"12 Example St, Orangeburg, SC 29115", **self.gps}
        self.post(self.worker, "/api/timeclock/pin", pin, 403)
        self.post(self.f.owner, "/api/timeclock/pin", pin)
        result = self.post(self.phone, self.punch, dict(data,gps=dict(self.gps,address="Do not trust")))
        self.assertEqual(result["address"], pin["address"])
        url = "/api/timeclock/history?card=" + str(result["card"])
        event = self.f.get(self.f.owner, url)[0]
        self.assertEqual(event["stamp"]["source"], "shop")
        self.assertEqual(event["stamp"]["accuracy"], 8.5)
        reviewer, _, _ = self.f.add_staff("reviewer", [(1,"time_approve")])
        self.assertNotIn("stamp", self.f.get(reviewer, url)[0])
        query = "/api/timeclock/weekly?week=2026-11-09"
        self.assertNotIn("punch_locations", self.f.get(reviewer, query)["cards"][0])
        self.assertEqual(self.f.get(self.f.owner, query)["cards"][0]["punch_locations"]["in"], event["stamp"])
        with patch("app.timeclock_api.time", return_value=1794659400):
            fmt = lambda at: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
            self.post(self.f.owner, "/api/timeclock/manual", {"worker":self.uid, "card": result["card"],
                "revision":1, "started":fmt(result["at"]+120), "ended":fmt(result["at"]+3600),
                "reason":"Correct the original start time"})
        updated = self.f.get(self.f.owner, query)["cards"][0]
        self.assertNotEqual(updated["started"], updated["punch_locations"]["in"]["recorded"])
        self.assertEqual(updated["punch_locations"], {"in":event["stamp"]})

    @patch("app.mobile_timeclock.time", return_value=1794652200)
    @patch("app.timeclock_location.HTTPSConnection")
    def test_retry_address_lookup_does_not_move_or_duplicate_the_punch(self, connection, now):
        self.temporary_staff_password()
        self.key.return_value = "fixture"
        auth = self.post(self.phone, self.verify, self.enroll())
        data = {"nonce":auth["nonce"], "action":"in", "location":1, "request_key":"gps", "gps":self.gps}
        remote = connection.return_value
        remote.request.side_effect = TimeoutError()
        result = self.post(self.phone, self.punch, data)
        self.assertIsNone(result["address"])
        self.assertEqual(self.post(self.phone, self.punch, data), result)
        remote.request.assert_called_once()
        self.assertNotIn("fixture", remote.request.call_args.args[1])
        self.assertNotIn("clock-worker", str(remote.request.call_args))
        remote.request.side_effect = None
        remote.getresponse.return_value.status = 200
        remote.getresponse.return_value.read.return_value = json.dumps({"results":[
            {"formatted_address":"48 Example St", "location":{"lat":33.503, "lng":-80.865}},
            {"formatted_address":"12 Example St", "location":{"lat":33.50235, "lng":-80.86577}}]})
        now.return_value += 30
        second = self.post(self.phone, self.verify, self.credentials)
        checkout = dict(data, nonce=second["nonce"], action="out",
                        gps=dict(self.gps,latitude=33.503,longitude=-80.865,captured=now.return_value))
        self.assertEqual(self.post(self.phone, self.punch, checkout)["address"], "48 Example St")
        with self.f.main.get_db() as db:
            self.assertIsNone(geo.stamps(db, result["card"])["in"]["address"])
        geo.retry_pending(self.f.main, 1794652261)
        geo.retry_pending(self.f.main, 1794653000)
        self.assertEqual(remote.request.call_count, 3)
        with self.f.main.get_db() as db:
            self.assertEqual(geo.stamps(db, result["card"])["out"]["address"], "48 Example St")
            stamp = geo.stamps(db, result["card"])["in"]
            self.assertEqual(stamp["address"], "12 Example St")
            self.assertEqual(stamp["recorded"], 1794652200)
            self.assertEqual(db.execute("SELECT count(*) FROM time_cards WHERE worker=?", (self.uid,)).fetchone()[0], 1)

    @patch("app.mobile_timeclock.time", return_value=1794652200)
    def test_off_site_label_requires_a_valid_pin_and_a_clear_gps_reading(self, now):
        query = "/api/timeclock/weekly?week=2026-11-09"
        def punches():
            return self.f.get(self.f.owner, query)["cards"][0]["punch_locations"]

        for action, latitude, accuracy in (("in", 33.522, 8), ("out", 33.503, 90)):
            auth = self.post(self.phone, self.verify, self.staff_credentials)
            point = dict(self.gps, latitude=latitude, accuracy=accuracy, captured=now.return_value)
            self.post(self.phone, self.punch, {"nonce":auth["nonce"], "request_key":action,
                      "action":action, "location":1, "gps":point})
            now.return_value += 60
        self.assertNotIn("off_site_meters", punches()["in"])
        with self.f.main.get_db() as db:
            address = geo.registered_address(self.f.main, db, 1)
        self.post(self.f.owner, "/api/timeclock/pin", {"location":1, "address":address, **self.gps})
        points = punches()
        self.assertIsNone(points["in"]["address"])
        self.assertGreater(points["in"]["off_site_meters"], 2000)
        self.assertNotIn("off_site_meters", points["out"])
        with self.f.main.get_rw() as db:
            db.execute("UPDATE time_punch_locations SET accuracy=200 WHERE action='in'")
        self.assertNotIn("off_site_meters", punches()["in"])
        with self.f.main.get_rw() as db:
            db.execute("UPDATE time_punch_locations SET accuracy=8 WHERE action='in'")
            db.execute("UPDATE settings SET value='A different address' WHERE key='shop_addr1'")
        self.assertNotIn("off_site_meters", punches()["in"])

    def test_disable_and_expiration(self):
        self.temporary_staff_password()
        with patch("app.mobile_timeclock.time", return_value=1794652200) as now:
            form = self.enroll()
            now.return_value += 301
            self.post(self.phone, self.verify, form, 403)
            auth = self.post(self.phone, self.verify, self.enroll())
            with self.f.main.get_rw() as db:
                db.execute("UPDATE time_profiles SET enabled=0 WHERE worker=?", (self.uid,))
            self.post(self.phone, self.verify, self.credentials, 401)
            self.post(self.phone, self.punch, {"nonce": auth["nonce"], "action": "in", "location": 1,
                                               "request_key": "one"}, 403)
