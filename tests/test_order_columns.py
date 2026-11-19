"""Per-login Orders columns, safe defaults, recipient lookup and sort."""
from contextlib import closing
import json
import unittest

import test_locations
from app import staff


class OrderColumnsTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.route = "/api/staff/order-columns"

    def test_defaults_include_recipient_and_hide_employee_and_designer(self):
        value = self.pos.get(self.owner, self.route)
        self.assertIn("recipient", value["columns"])
        self.assertNotIn("employee", value["columns"])
        self.assertNotIn("designer", value["columns"])
        self.assertFalse(value["customized"])
        self.assertEqual(value["columns"], value["defaults"])
        self.assertEqual([c["key"] for c in value["available"] if c["required"]], ["order"])
        self.assertEqual(self.pos.get(self.owner, "/api/orders")["column_preferences"], value)

    def test_preferences_follow_only_the_login_across_devices_and_locations(self):
        cashier, _, _ = self.pos.add_staff("column-cashier", [(1, "sales"), (self.pos.branch, "sales")])
        selected = self.pos.post(cashier, self.route, {"columns": ["designer", "order", "recipient"]})
        self.assertEqual(selected["columns"], ["order", "recipient", "designer"])
        self.assertTrue(selected["customized"])
        self.assertFalse(self.pos.get(self.owner, self.route)["customized"])
        fresh = self.pos.client()
        self.assertEqual(fresh.post("/login", data={"username": "column-cashier", "password": "staff permanent password"}).status_code, 303)
        self.assertEqual(self.pos.get(fresh, self.route), selected)
        self.pos.post(cashier, "/api/staff/location", {"location_id": self.pos.branch})
        self.assertEqual(self.pos.get(cashier, "/api/orders")["column_preferences"], selected)
        self.assertEqual(cashier.post("/logout").status_code, 303)
        self.assertEqual(cashier.post("/login", data={"username": "admin", "password": "owner password long"}).status_code, 303)
        self.assertFalse(self.pos.get(cashier, self.route)["customized"])

    def test_reset_restores_defaults_without_changing_text_preferences(self):
        display = {"text_size": 150, "bold": False}
        self.pos.post(self.owner, "/api/staff/display", display)
        self.pos.post(self.owner, self.route, {"columns": ["order", "employee"]})
        self.assertEqual(self.pos.get(self.owner, "/api/staff/session")["display"], display)
        self.pos.post(self.owner, "/api/staff/display", {"text_size": 115, "bold": True})
        self.assertEqual(self.pos.get(self.owner, self.route)["columns"], ["order", "employee"])
        result = self.pos.post(self.owner, self.route, {"reset": True})
        self.assertEqual(result["columns"], result["defaults"])
        self.assertFalse(result["customized"])
        self.assertEqual(self.pos.get(self.owner, "/api/staff/session")["display"], {"text_size": 115, "bold": True})

    def test_invalid_and_impersonating_preferences_do_not_change_any_layout(self):
        before = self.pos.get(self.owner, self.route)
        for body in ({}, {"reset": 1}, {"reset": False}, {"reset": True, "columns": ["order"]},
                     {"columns": []}, {"columns": ["recipient"]}, {"columns": ["order", "order"]},
                     {"columns": ["order", "password"]}, {"columns": ["order", True]}, {"columns": "order"},
                     {"columns": ["order", {}]}, {"columns": ["order"], "staff_id": 1}):
            with self.subTest(body=body):
                self.pos.post(self.owner, self.route, body, 400)
                self.assertEqual(self.pos.get(self.owner, self.route), before)
        restricted, _, _ = self.pos.add_staff("column-clock", [(1, "timeclock_only")])
        self.pos.get(restricted, self.route, 403)
        self.pos.post(restricted, self.route, {"columns": ["order"]}, 403)
        self.assertEqual(self.pos.client().post(self.route, json={"reset": True}).status_code, 303)

    def test_recipient_names_can_be_displayed_sorted_and_searched(self):
        ids = []
        for name in ("Zeta Recipient", "alpha Recipient"):
            result = self.pos.post(self.owner, "/api/orders", {"payment_method": "cash", "recipient_name": name,
                "items": [{"name": "Roses", "price": "10"}], "delivery_charge": 0})
            ids.append(result["entity_id"])
        data = self.pos.get(self.owner, "/api/orders?sort=recipient&dir=ASC")
        names = [row["recipient_name"] for row in data["rows"] if row["entity_id"] in ids]
        self.assertEqual(names, ["alpha Recipient", "Zeta Recipient"])
        found = self.pos.get(self.owner, "/api/orders?q=lpha%20Recipient")["rows"]
        self.assertEqual([row["entity_id"] for row in found], [ids[1]])

    def test_existing_profile_migration_and_corrupt_preference_fallback(self):
        uid = self.pos.get(self.owner, "/api/staff/session")["staff_id"]
        self.pos.post(self.owner, "/api/staff/display", {"text_size": 130, "bold": False})
        with closing(self.main.get_rw()) as db, db:
            db.execute("ALTER TABLE staff_display_preferences DROP COLUMN order_columns")
            staff.migrate(db)
            self.assertEqual(staff.order_columns_view(db, uid)["columns"], list(staff.DEFAULT_ORDER_COLUMNS))
            db.execute("UPDATE staff_display_preferences SET order_columns='invalid json' WHERE staff_id=?", (uid,))
        self.assertFalse(self.pos.get(self.owner, self.route)["customized"])
        self.assertEqual(self.pos.get(self.owner, "/api/staff/session")["display"], {"text_size": 130, "bold": False})
