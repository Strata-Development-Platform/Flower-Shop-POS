import unittest
from unittest.mock import patch

import test_locations


class MobileClockTest(unittest.TestCase):
    verify = "/timeclock/api/verify"
    punch = "/timeclock/api/punch"
    reset = "/api/timeclock/reset_app_password"
    credentials = {"username": "clock-worker", "password": "separate clock password"}

    def setUp(self):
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
            self.assertEqual(manifest["start_url"], "/timeclock")
            self.assertEqual(manifest["display"], "standalone")
            for icon in manifest["icons"]:
                self.assertEqual(self.phone.get(icon["src"]).status_code, 200)
            script = self.phone.get("/timeclock/worker.js")
            self.assertEqual(script.headers["service-worker-allowed"], "/timeclock")
            self.assertEqual(self.phone.post(self.verify, json={}, headers={"Origin": "https://other.test"}).status_code, 403)
            self.enroll()
        http = TestClient(self.f.main.app, base_url="http://pos.example.test", follow_redirects=False)
        self.assertEqual(http.get("/timeclock").status_code, 403)
        self.assertEqual(http.post(self.verify, json={}).status_code, 403)

    def test_new_worker_can_enroll_while_pos_password_remains_temporary(self):
        with self.f.main.get_rw() as db:
            db.execute("UPDATE staff_accounts SET must_change_password=1 WHERE id=?", (self.uid,))
        first = self.post(self.phone, self.verify, self.enroll())
        self.post(self.phone, self.punch, {"nonce": first["nonce"], "request_key": "in",
                                           "location": 1, "action": "in"})
        with self.f.main.get_db() as db:
            self.assertEqual(db.execute("SELECT must_change_password FROM staff_accounts WHERE id=?",
                                        (self.uid,)).fetchone()[0], 1)

    def test_setup_is_scoped_and_cannot_overwrite_password(self):
        self.post(self.phone, self.verify, {"username": "unknown"}, 401)
        form = self.enroll()
        self.post(self.other, self.verify, form, 403)
        self.post(self.phone, self.verify, dict(form, confirm_password="oops"), 400)
        result = self.post(self.phone, self.verify, form)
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
        self.enroll()

    def test_punches_use_existing_cards_and_only_authorized_locations(self):
        with patch("app.mobile_timeclock.time", return_value=1794652200) as now:
            auth = self.post(self.phone, self.verify, self.enroll())
            data = {"nonce": auth["nonce"], "action": "in", "location": 1, "request_key": "one", "worker": 999}
            self.post(self.other, self.punch, data, 403)
            self.post(self.phone, self.punch, dict(data, location=self.f.branch), 403)
            first = self.post(self.phone, self.punch, data)
            self.assertEqual(self.post(self.phone, self.punch, data), first)
            self.post(self.phone, self.punch, dict(data, action="out"), 403)
            for offset, action in [(600, "break_unpaid"), (900, "break_end"), (3600, "out")]:
                now.return_value = 1794652200 + offset
                auth = self.post(self.phone, self.verify, self.credentials)
                self.assertIn(action, auth["actions"])
                self.post(self.phone, self.punch, dict(data, nonce=auth["nonce"], action=action))
            auth = self.post(self.phone, self.verify, self.credentials)
            self.assertEqual(auth["status"], "off")
            self.assertEqual(auth["week"]["paid"], 3300)
            with self.f.main.get_db() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM time_cards WHERE worker=?", (self.uid,)).fetchone()[0], 1)
            now.return_value += 91
            self.post(self.phone, self.punch, dict(data, nonce=auth["nonce"]), 403)

    def test_disable_and_expiration(self):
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
