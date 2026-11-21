"""Vendor spending, invoice corrections, access boundaries and backup compatibility."""
from contextlib import closing
import io
import json
import unittest
from zipfile import ZipFile

import test_locations
from app import vendor_billing


class VendorBillingTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.counter = 0
        self.vendor = self.pos.post(self.owner, "/api/vendor-billing/vendors", {"name": "Flower Supplier", "phone": "8035550100"})

    def invoice(self, **fields):
        self.counter += 1
        return {"vendor_id": self.vendor["id"], "number": f"INV-{self.counter}", "invoice_date": "2024-03-31",
                "total_amount": "25.10", "paid_amount": "5.00", "request_key": f"vendor-invoice-request-{self.counter:04}", **fields}

    def save(self, body, status=200, client=None):
        return self.pos.post(client or self.owner, "/api/vendor-billing/invoices", body, status)

    def report(self, **params):
        from urllib.parse import urlencode
        return self.pos.get(self.owner, "/api/vendor-billing/invoices?" + urlencode({"date": "2024-03-31", "period": "daily", **params}))

    def test_invoice_retries_duplicate_numbers_and_invalid_inputs_do_not_duplicate_spending(self):
        body = self.invoice(number="  Ref-001  ")
        created = self.save(body)
        self.assertEqual(self.save(body)["id"], created["id"])
        self.assertEqual(created["number"], "Ref-001")
        self.save({**body, "total_amount": "26"}, 409)
        self.save(self.invoice(number="ref-001"), 409)
        for changes in ({"total_amount": "1.001"}, {"total_amount": "NaN"}, {"total_amount": "-1"},
                        {"total_amount": True}, {"paid_amount": "26"}, {"invoice_date": "2024-02-30"},
                        {"due_date": "2024-03-30"}, {"vendor_id": True}, {"number": ""}, {"vendor_id": 999999}):
            with self.subTest(changes=changes):
                self.save(self.invoice(**changes), 400)
        totals = self.report()["totals"]
        self.assertEqual(totals, {"total_cents": 2510, "paid_cents": 500, "outstanding_cents": 2010, "invoice_count": 1})

    def test_daily_monthly_quarterly_yearly_vendor_totals_use_invoice_dates_and_ignore_service_imports(self):
        other = self.pos.post(self.owner, "/api/vendor-billing/vendors", {"name": "Supply Company"})
        for day, amount in (("2023-12-31", "100"), ("2024-01-01", "10"), ("2024-02-29", "20"),
                            ("2024-03-31", "30"), ("2024-04-01", "40"), ("2024-12-31", "50"), ("2025-01-01", "200")):
            self.save(self.invoice(invoice_date=day, total_amount=amount, paid_amount="0"))
        self.save(self.invoice(vendor_id=other["id"], total_amount="60", paid_amount="60"))
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO billing_invoices(number,date,total) VALUES('legacy-service','2024-03-31',999999)")
        for period, total in (("daily", 9000), ("monthly", 9000), ("quarterly", 12000), ("yearly", 21000)):
            result = self.report(period=period, pageSize=1)
            self.assertEqual(result["totals"]["total_cents"], total)
            self.assertEqual(sum(v["total_cents"] for v in result["by_vendor"]), total)
            self.assertEqual(len(result["rows"]), 1)
        quarter = self.report(period="quarterly")
        self.assertEqual((quarter["from"], quarter["to"]), ("2024-01-01", "2024-03-31"))
        fourth = self.report(period="quarterly", date="2024-12-31")
        self.assertEqual((fourth["from"], fourth["to"], fourth["totals"]["total_cents"]), ("2024-10-01", "2024-12-31", 5000))
        self.assertEqual(self.report(period="yearly", vendor_id=other["id"])["totals"]["total_cents"], 6000)

    def test_corrections_and_voids_are_versioned_and_audited(self):
        saved = self.save(self.invoice())
        body = self.invoice(number=saved["number"], total_amount="35.25", paid_amount="35.25", version=saved["version"])
        response = self.owner.put(f"/api/vendor-billing/invoices/{saved['id']}", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()
        self.assertEqual((updated["status"], updated["version"]), ("Paid", 2))
        self.assertEqual(self.owner.put(f"/api/vendor-billing/invoices/{saved['id']}", json=body).status_code, 409)
        self.pos.post(self.owner, f"/api/vendor-billing/invoices/{saved['id']}/void", {"version": 2, "reason": "Duplicate document"})
        self.assertEqual(self.report()["totals"]["total_cents"], 0)
        self.assertEqual(self.report(include_voided="1")["rows"][0]["status"], "Voided")
        self.assertEqual(self.owner.put(f"/api/vendor-billing/invoices/{saved['id']}", json={**body, "version": 3}).status_code, 409)
        self.save(self.invoice(number=saved["number"]))
        with closing(self.main.get_db()) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT field FROM audit_log WHERE tbl='vendor_invoices' AND row_id=? ORDER BY id", (str(saved["id"]),))], ["create", "edit", "void"])
        profile = self.owner.put(f"/api/vendor-billing/vendors/{self.vendor['id']}", json={"name": "Renamed supplier", "version": 1})
        self.assertEqual(profile.status_code, 200, profile.text)
        self.assertEqual(self.report()["by_vendor"][0]["vendor_name"], "Renamed supplier")
        self.assertEqual(self.owner.put(f"/api/vendor-billing/vendors/{self.vendor['id']}", json={"name": "Stale name", "version": 1}).status_code, 409)

    def test_permissions_and_locations_prevent_cross_branch_edits(self):
        seller, _, _ = self.pos.add_staff("vendor-sales", [(1, "sales")])
        manager, _, _ = self.pos.add_staff("vendor-manager", [(1, "manager")])
        saved = self.save(self.invoice())
        for client in (seller, manager):
            self.pos.get(client, "/api/vendor-billing/vendors", 403)
            self.pos.get(client, "/api/vendor-billing/invoices", 403)
            self.save(self.invoice(), 403, client)
            self.assertEqual(client.put(f"/api/vendor-billing/invoices/{saved['id']}", json={}).status_code, 403)
            self.pos.post(client, f"/api/vendor-billing/invoices/{saved['id']}/void", {"reason": "Denied", "version": 1}, 403)
        self.pos.post(self.owner, "/api/staff/location", {"location_id": self.pos.branch})
        self.pos.get(self.owner, f"/api/vendor-billing/invoices/{saved['id']}", 404)
        self.assertEqual(self.report()["total"], 0)
        second = self.save(self.invoice(total_amount="50"))
        self.pos.post(self.owner, "/api/staff/location", {"location_id": 1})
        self.pos.post(self.owner, f"/api/vendor-billing/invoices/{second['id']}/void", {"reason": "Wrong location", "version": 1}, 404)
        self.assertEqual(self.report()["totals"]["total_cents"], 2510)
        for invalid in (0, -1, 2**80):
            self.pos.get(self.owner, f"/api/vendor-billing/invoices/{invalid}", 404)
            self.assertEqual(self.owner.put(f"/api/vendor-billing/vendors/{invalid}", json={"name": "Invalid"}).status_code, 404)
        self.pos.post(self.owner, "/api/staff/location", {"location_id": None})
        self.assertEqual(self.report()["totals"]["total_cents"], 7510)
        self.save(self.invoice(), 400)

    def test_export_includes_all_filtered_invoices_and_escapes_spreadsheet_formulas(self):
        strange = self.pos.post(self.owner, "/api/vendor-billing/vendors", {"name": '=HYPERLINK("bad")'})
        for n in range(3):
            self.save(self.invoice(vendor_id=strange["id"], number=f"=INV-{n}", description="Line one\nLine two"))
        self.save(self.invoice())
        response = self.owner.get(f"/api/vendor-billing/export?date=2024-03-31&period=daily&vendor_id={strange['id']}&pageSize=1")
        self.assertEqual(response.status_code, 200)
        import csv
        rows = list(csv.reader(io.StringIO(response.text)))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row[0].startswith("'=") and row[1].startswith("'=") for row in rows[1:]))
        self.assertEqual(rows[1][-1], "Line one\nLine two")

    def test_vendor_records_are_in_backups_and_older_backups_remain_compatible(self):
        from pathlib import Path
        from app import backup_restore
        with closing(self.main.get_rw()) as db:
            db.executescript(Path("src/schema_reference.sql").read_text())
        saved = self.save(self.invoice())
        backup = self.owner.get("/api/admin/backup/download?category=records")
        self.assertEqual(backup.status_code, 200)
        with ZipFile(io.BytesIO(backup.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertIn("vendors", manifest["categories"]["records"]["tables"])
            self.assertIn("vendor_invoices", manifest["categories"]["records"]["tables"])
            invoice_rows = archive.read("data/vendor_invoices.jsonl")
            self.assertIn(b"INV-1", invoice_rows)
            legacy = io.BytesIO()
            old_manifest = json.loads(json.dumps(manifest))
            for table in ("vendors", "vendor_invoices"):
                old_manifest["categories"]["records"]["tables"].pop(table)
            with ZipFile(legacy, "w") as old:
                for name in archive.namelist():
                    if name in ("data/vendors.jsonl", "data/vendor_invoices.jsonl"):
                        continue
                    old.writestr(name, json.dumps(old_manifest) if name == "manifest.json" else archive.read(name))
            with ZipFile(io.BytesIO(legacy.getvalue())) as old:
                backup_restore.read_manifest(old)
        preview = self.owner.post("/api/admin/backup/preview", content=backup.content, headers={"Content-Type": "application/zip"})
        self.assertEqual(preview.status_code, 200, preview.text)
        with closing(self.main.get_rw()) as db, db:
            self.main.db_schema.initialize(db)
            self.main.db_schema.initialize(db)
        self.assertEqual(self.report()["rows"][0]["id"], saved["id"])


class VendorPeriodTest(unittest.TestCase):
    def test_invalid_periods_and_dates_are_rejected(self):
        for params in ({"period": "weekly"}, {"date": "bad"}, {"date": "2024-02-30"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                vendor_billing.period_dates(params)
