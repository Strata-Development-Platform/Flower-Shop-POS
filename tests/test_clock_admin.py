"""Admin timeclock and pay-period boundary tests using signed-in HTTP clients."""
from unittest import TestCase
from unittest.mock import patch

import test_locations as fixtures
from app import timeclock as tc, timeclock_api


class TimeclockAdminTests(TestCase):
    for helper in ("client", "sign_in_temporary", "change_temporary_password", "post", "get", "add_staff"):
        locals()[helper] = getattr(fixtures.LocationTest, helper)

    def setUp(self):
        fixtures.LocationTest.setUp(self)
        self.enterContext(patch.object(timeclock_api, "time", return_value=tc.timestamp("2026-12-14T15:00:00Z")))
        self.schedule = self.post(self.owner, "/api/timeclock/schedule", {
            "name": "Weekly", "employer": "Test florist", "zone": "America/New_York",
            "jurisdiction": "US-SC", "currency": "USD", "frequency": "weekly", "anchor": "2026-12-07"})["id"]
        self.base = {"schedule": self.schedule, "date": "2026-12-07"}
        self.query = "/api/payroll?schedule=%s&date=2026-12-07" % self.schedule

    def employee(self, username, **values):
        return self.post(self.owner, "/api/timeclock/employee", {
            "username": username, "name": username.title(), "password": "timeclock example",
            "locations": [1], "schedule": self.schedule, "amount": "18.00", "starts": "2026-12-01",
            "overtime_eligible": 0, **values})["worker"]

    def shift(self, worker, day=8, **values):
        return self.post(self.owner, "/api/timeclock/manual", {
            "worker": worker, "location": 1, "started": f"2026-12-{day:02}T09:00:00-05:00",
            "ended": f"2026-12-{day:02}T17:00:00-05:00", "reason": "Missed punch", **values})["card"]

    def pay(self, action, status=200, client=None, **values):
        return self.post(client or self.owner, "/api/payroll", {**self.base, "action": action, **values}, status)

    def test_linked_employee_uses_staff_password_until_an_app_password_is_assigned(self):
        _, uid, _ = self.add_staff("linked", [(1,"sales")])
        phone = self.client()
        verify = "/timeclock/api/verify"
        login = {"username":"linked", "password":"staff permanent password"}
        self.post(phone, verify, login, 401)
        self.employee("linked", worker=uid, password="")
        auth = self.post(phone, verify, login)
        self.assertFalse(phone.cookies.get(self.main.COOKIE))
        self.post(phone, verify, dict(login,password=""), 401)
        self.employee("linked", worker=uid, password="dedicated clock password")
        self.post(phone, "/timeclock/api/week", {"nonce":auth["nonce"],"week":auth["week"]["previous"]}, 403)
        self.post(phone, verify, login, 401)
        self.post(phone, verify, dict(login, password="dedicated clock password"))
        self.post(self.owner, "/api/timeclock/reset_app_password", {"worker":uid})
        self.post(phone, verify, login)
        self.post(self.owner, "/api/timeclock/remove_employee", {"worker":uid})
        self.post(phone, verify, login, 401)

    def test_employee_setup_rollback_password_edit_and_safe_removal(self):
        self.post(self.owner, "/api/timeclock/employee", {"name":"New", "username":"new",
            "schedule":self.schedule, "locations":[1], "password":"clock access", "amount":"oops",
            "starts":"2026-12-01"}, 400)
        uid = self.employee("new")
        self.post(self.owner, "/api/timeclock/employee", {"worker":uid, "name":"Alex Smith", "username":"alex",
            "locations":[self.branch], "schedule":self.schedule, "password":"updated clock password",
            "amount":"18.50", "starts":"2026-12-01"})
        with self.main.get_db() as db:
            self.assertEqual([row[0] for row in db.execute("SELECT amount FROM time_rates WHERE worker=?", (uid,))],
                             ["18.50"])
        auth = self.post(self.owner, "/timeclock/api/verify", {"username":"alex", "password":"updated clock password"})
        self.assertEqual(auth["worker"],"Alex Smith")
        self.assertEqual([l["id"] for l in auth["locations"]], [self.branch])
        self.assertFalse(self.post(self.owner, "/api/timeclock/remove_employee", {"worker":uid})["archived"])
        with self.main.get_db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM staff_accounts WHERE id=?", (uid,)).fetchone())
        staff, sid, _ = self.add_staff("linked", [(1,"sales")])
        self.employee("linked", worker=sid)
        self.assertTrue(self.post(self.owner, "/api/timeclock/remove_employee", {"worker":sid})["archived"])
        self.get(staff, "/api/orders")
        self.post(staff, "/api/timeclock/verify", {"self":True},403)
        with self.main.get_db() as db:
            self.assertEqual([row[0] for row in db.execute("SELECT grant_name FROM staff_locations WHERE staff_id=?", (sid,))], ["sales"])

    def test_reviewer_and_employee_cannot_correct_or_apply_requests(self):
        reviewer, _, _ = self.add_staff("review", [(1, "time_approve")])
        staff, sid, _ = self.add_staff("worker", [(1,"sales")])
        self.employee("worker", worker=sid)
        card = self.shift(sid)
        change = {"card":card,"revision":1,"worker":sid,"location":1,"started":"2026-12-08T09:00:00-05:00",
                  "ended":"2026-12-08T16:30:00-05:00","reason":"Left early"}
        request = self.post(staff, "/api/timeclock/request",change)["id"]
        for client in (staff, reviewer):
            self.post(client, "/api/timeclock/manual",change,403)
            self.post(client, "/api/timeclock/manual",{},403)
            self.post(client, "/api/timeclock/review",{"id":request,"approve":True},403)
            self.post(client, "/api/timeclock/remove_employee",{"worker":sid},403)
            self.post(client, "/api/timeclock/employee",{},403)
        url = "/api/timeclock/weekly?week=2026-12-08"
        self.assertNotIn("data-time-edit", self.get(reviewer,url)["weekly_grid"])
        self.post(self.owner, "/api/timeclock/review",{"id":request,"approve":True})
        self.post(self.owner, "/api/timeclock/manual", change,409)
        self.assertTrue(self.post(self.owner,"/api/timeclock/remove_employee",{"worker":sid})["archived"])
        data = self.get(self.owner,url)
        self.assertTrue(data["cards"][0]["corrected"])
        self.assertEqual(data["week_grid"]["rows"][0]["paid"],27000)
        self.assertEqual(data["week_totals"][0]["pay_periods"][0]["paid"],27000)
        self.assertEqual(self.get(self.owner,self.query)["captured"]["totals"]["gross"],13500)

    def test_manual_payments_freeze_hours_then_close_only_after_final_payment(self):
        first, second, zero = self.employee("alex"), self.employee("jamie"), self.employee("sam")
        ids = [self.shift(first),self.shift(second),self.shift(first,10)]
        self.post(self.owner,"/api/timeclock/employee",{"worker":first,"username":"alex","name":"Alex",
            "schedule":self.schedule,"locations":[1],"amount":"20.00","starts":"2026-12-10"})
        review = self.get(self.owner,"/api/payroll?due=1")
        self.assertEqual(review["period"]["start_day"],"2026-12-07")
        self.assertIn("2026-12-14",[d["start_day"] for d in review["dates"]])
        staff = {p["worker"]:p for p in review["captured"]["workers"]}
        self.assertEqual((staff[first]["gross"],staff[second]["gross"],staff[zero]["paid"]), (30400,14400,0))
        self.assertIn("Confirm zero hours",staff[zero]["flags"])
        self.assertEqual(staff[zero]["hourly_rate"], "18.00")
        self.post(self.owner,"/api/timeclock/approve",{"cards":[{"id":cid,"revision":1} for cid in ids]})
        self.pay("line",worker=zero,code="Zero hours",reason="Did not work")
        pid = self.get(self.owner,self.query)["period"]["id"]
        self.post(self.owner,"/api/timeclock/close",{"id":pid},409)
        run = self.pay("prepare")["run"]
        self.base.update(run=run,digest=self.get(self.owner,self.query)["run"]["digest"])
        self.pay("approve")
        self.assertIsNone(self.get(self.owner,self.query)["period"]["closed"])
        locked = self.get(self.owner,"/api/timeclock/weekly?week=2026-12-08")
        self.assertTrue(locked["cards"][0]["locked"])
        self.post(self.owner,"/api/timeclock/manual",{"worker":second,"location":1,"started":"2026-12-09T08:00:00-05:00",
            "ended":"2026-12-09T10:00:00-05:00","reason":"late entry"},409)
        self.post(self.owner, "/api/timeclock/rate", {"worker":second, "unit":"hour", "amount":"99",
            "starts":"2026-12-01", "supersede":True}, 409)
        self.post(self.owner,"/api/timeclock/close",{"id":pid},409)
        self.pay("close",409)
        args = {"confirmed":True,"paid_on":"2026-12-14"}
        reviewer, _, _ = self.add_staff("payroll",[(1,"payroll_reconcile"),(1,"payroll_view")])
        self.pay("mark_paid",403,reviewer,all=True,**args)
        self.pay("mark_paid",400,worker=first,confirmed=True,paid_on="2027-01-01")
        self.pay("mark_paid",409,worker=first,digest="stale",**args)
        self.pay("mark_paid",worker=first,**args)
        self.pay("mark_paid",409,worker=first,**args)
        self.pay("close",409)
        self.pay("return",409,reason="Test")
        self.pay("submit",409,provider_ref="already started")
        self.assertEqual(self.get(self.owner,self.query)["payments"], {str(first):"2026-12-14"})
        self.pay("mark_paid",all=True,**args)
        self.pay("close",403,reviewer)
        self.assertIsNone(self.get(self.owner,self.query)["period"]["closed"])
        self.assertEqual(self.pay("close"), self.pay("close"))
        final = self.get(self.owner,self.query)
        self.assertTrue(final["period"]["closed"])
        self.assertEqual(final["run"]["actual_cents"],44800)
        self.assertEqual(sum(e["action"]=="period_closed" for e in final["events"]),1)
        self.post(self.owner,"/api/timeclock/reopen",{"id":pid,"reason":"Test"},409)
        self.assertTrue(self.post(self.owner,"/api/timeclock/remove_employee",{"worker":zero})["archived"])
        self.assertEqual(self.get(self.owner,self.query)["captured"],final["captured"])
