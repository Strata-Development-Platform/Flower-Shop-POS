"""Tests for the reusable operational Floranext importer.

Everything here is synthetic (fictional names/amounts).  The tests build a
disposable database from the repository schema, run the importer through its
public CLI, and assert the operational guarantees: dry-run writes nothing,
apply is idempotent, an interrupted run resumes without duplicates, the
crosswalk is populated, balances reconcile to zero, and rollback restores.
"""
import contextlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "migration-tools" / "floranext"
sys.path.insert(0, str(TOOLS))
import operational  # noqa: E402
from operational import engine, sources, writers  # noqa: E402


def _schema_script(con):
    for name in ("schema.sql", "schema_writes.sql", "schema_reference.sql", "schema_proposals.sql"):
        path = ROOT / "src" / name
        if path.exists():
            con.executescript(path.read_text())


CUSTOMERS = [
    {"entity_id": 9001, "name": "Alice Example", "email": "alice@example.test", "group_id": "1",
     "billing_telephone": "555-0100", "billing_postcode": "29115", "billing_region": "SC",
     "billing_country_id": "US", "billing_street": "1 Example Way", "billing_city": "Orangeburg",
     "billing_full": "1 Example Way, Orangeburg, SC, 29115", "created_at": "2025-01-02 10:00:00"},
    {"entity_id": 9002, "name": "Bob Sample", "email": "bob@example.test", "group_id": "1",
     "billing_telephone": "555-0111", "billing_postcode": "29116", "billing_region": "SC",
     "billing_country_id": "US", "billing_street": "2 Example Way", "billing_city": "Orangeburg",
     "billing_full": "2 Example Way, Orangeburg, SC, 29116", "created_at": "2025-01-03 10:00:00"},
]

ORDERS = [
    {"entity_id": 1001, "increment_id": "1001-HA", "customer_id": 9001,
     "customer_email": "alice@example.test", "customer_name": "Alice Example", "customer_group": "1",
     "status": "processing", "created_at": "2025-02-01 09:00:00", "delivery_date": "2025-02-03 00:00:00",
     "delivery_status": "0", "delivery_type": "1", "order_type": "0",
     "billing_address": "1 Example Way, Orangeburg, SC, 29115",
     "shipping_address": "1 Example Way, Orangeburg, SC, 29115", "shipping_information": "",
     "store_name": "Example Store", "order_currency_code": "USD", "payment_method": "house account",
     "print_status": "0", "subtotal": "50.00", "shipping_and_handling": "0.00",
     "base_grand_total": "50.00", "grand_total": "50.00", "total_paid": "0.00", "total_refunded": "0.00",
     "billing_name": "Alice Example", "shipping_name": "Alice Example"},
    {"entity_id": 1002, "increment_id": "1002", "customer_id": 9002,
     "customer_email": "bob@example.test", "customer_name": "Bob Sample", "customer_group": "1",
     "status": "closed", "created_at": "2025-02-02 09:00:00", "delivery_date": "2025-02-04 00:00:00",
     "delivery_status": "1", "delivery_type": "1", "order_type": "0",
     "billing_address": "2 Example Way, Orangeburg, SC, 29116",
     "shipping_address": "2 Example Way, Orangeburg, SC, 29116", "shipping_information": "",
     "store_name": "Example Store", "order_currency_code": "USD", "payment_method": "cash",
     "print_status": "1", "subtotal": "30.00", "shipping_and_handling": "0.00",
     "base_grand_total": "30.00", "grand_total": "30.00", "total_paid": "30.00", "total_refunded": "0.00",
     "billing_name": "Bob Sample", "shipping_name": "Bob Sample"},
    {"entity_id": 1003, "increment_id": "1003", "customer_id": 0,
     "customer_email": "guest@example.test", "customer_name": "Guest Buyer", "customer_group": "0",
     "status": "closed", "created_at": "2025-02-03 09:00:00", "delivery_date": "2025-02-05 00:00:00",
     "delivery_status": "1", "delivery_type": "0", "order_type": "0",
     "billing_address": "3 Example Way, Orangeburg, SC, 29117", "shipping_address": "",
     "shipping_information": "Pickup", "store_name": "Example Store", "order_currency_code": "USD",
     "payment_method": "cash", "print_status": "1", "subtotal": "20.00",
     "shipping_and_handling": "0.00", "base_grand_total": "20.00", "grand_total": "20.00",
     "total_paid": "20.00", "total_refunded": "0.00", "billing_name": "Guest Buyer",
     "shipping_name": "Guest Buyer"},
]

DETAILS = [
    {"entity_id": 1002, "detail_status": "Complete", "tables": [
        {"headers": ["Product", "Category", "Price", "Qty", "Subtotal", "Tax", "Discount", "Row Total"],
         "rows": [["Sample Bouquet\nID: FSN-0001", "Bouquets", "$30.00", "1", "$30.00", "$0.00", "$0.00", "$30.00"]]},
        {"headers": ["Label", "Value"], "rows": [["Order Type", "Phone / Delivery"], ["Payment Method", "Cash"]]}]}
]

SALES_CSV = (
    "Transaction Type,Order #,Grand Total,Tax,Tax Rate,Payment Method,Order Date,Wire Out Fee,Discount,Tips,Gift Cards,Product Markup,Product Total,Nontaxable Delivery\n"
    "Sale,1002,30.00,0.00,,Cash,2025-03-01 10:00:00,,,,,30.00,0.00\n"
    "Sale,1003,20.00,0.00,,Cash,2025-03-02 10:00:00,,,,,20.00,0.00\n"
    "House Account Payment,1001,10.00,0.00,,House Account,2025-03-05 10:00:00,,,,,0.00,0.00\n"
)

ACCOUNTS_CSV = "Customer ID,Due,Credit\n9001,50.00,0.00\n9002,0.00,10.00\n"

PRODUCTS_CSV = (
    "ID,Name,Price,Cost,Categories,Disabled\n"
    "FSN-0001,Sample Bouquet,30.00,12.00,Bouquets,0\n"
    "FSN-0002,Sample Arrangement,45.00,18.00,Arrangements,0\n"
)


class OperationalImporterTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bundle = self.root / "bundle"
        self.bundle.mkdir()
        (self.bundle / "customers-grid-rows.jsonl").write_text(
            "\n".join(json.dumps(row) for row in CUSTOMERS) + "\n")
        (self.bundle / "orders-grid-rows.jsonl").write_text(
            "\n".join(json.dumps(row) for row in ORDERS) + "\n")
        (self.bundle / "order-details.jsonl").write_text(
            "\n".join(json.dumps(row) for row in DETAILS) + "\n")
        (self.bundle / "report-sales-full-history.csv").write_text(SALES_CSV)
        (self.bundle / "houseaccount-normalized.csv").write_text(ACCOUNTS_CSV)
        (self.bundle / "products-from-grid.csv").write_text(PRODUCTS_CSV)
        self.package = self.root / "run"
        self.db = self.root / "pos.sqlite"
        con = sqlite3.connect(self.db)
        _schema_script(con)
        con.close()

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = operational.main(list(args))
        return code, out.getvalue()

    def apply(self, *extra):
        return self.run_cli("apply", "--bundle", str(self.bundle), "--db", str(self.db),
                            "--apply", "--cutoff", "2026-12-09", "--balance-entity-base", "9000000",
                            "--package", str(self.package), *extra)

    def verify(self):
        return self.run_cli("verify", "--bundle", str(self.bundle), "--db", str(self.db),
                            "--cutoff", "2026-12-09", "--package", str(self.package))

    def counts(self):
        con = sqlite3.connect(self.db)
        try:
            return {table: con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    for table in ("customers", "catalog", "orders", "order_items", "payments")}
        finally:
            con.close()

    def test_plan_counts_without_writing(self):
        code, out = self.run_cli("import-plan", "--bundle", str(self.bundle), "--db", str(self.db),
                                 "--cutoff", "2026-12-09", "--package", str(self.package))
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["counts"]["customers"], 2)
        self.assertEqual(report["counts"]["orders"], 3)
        self.assertEqual(report["counts"]["payments"], 3)
        self.assertEqual(self.counts()["orders"], 0)

    def test_apply_is_idempotent_and_balances_reconcile(self):
        code, out = self.apply()
        self.assertEqual(code, 0, out)
        first = self.counts()
        self.assertEqual(first["customers"], 2)
        self.assertEqual(first["orders"], 4)  # 3 imported + 1 opening balance
        self.assertEqual(first["payments"], 3)
        once = json.loads(out)["db"]
        code, out = self.apply()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.counts(), first)
        self.assertEqual(json.loads(out)["db"], once)
        con = sqlite3.connect(self.db)
        try:
            self.assertEqual(con.execute("SELECT count(*) FROM imported_customer_ids").fetchone()[0], 2)
            self.assertEqual(con.execute("SELECT count(*) FROM imported_order_ids").fetchone()[0], 4)
            self.assertEqual(con.execute("SELECT count(*) FROM customer_order_links").fetchone()[0], 3)
            self.assertEqual(con.execute("SELECT count(*) FROM imported_order_ids").fetchone()[0], 4)
        finally:
            con.close()
        code, out = self.verify()
        report = json.loads(out)
        self.assertEqual(code, 0, out)
        self.assertTrue(report["balances_ok"])
        self.assertEqual(report["balances"]["exceptions"], [])
        self.assertEqual(report["balances"]["source_total_due"], report["balances"]["target_total_due"])
        self.assertEqual(report["balances"]["source_total_credit"], report["balances"]["target_total_credit"])

    def test_interrupt_then_resume_without_duplicates(self):
        original = writers.write_orders
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("simulated interruption")
            return original(*args, **kwargs)

        writers.write_orders = flaky
        try:
            with self.assertRaises(RuntimeError):
                self.apply("--batch-size", "1")
        finally:
            writers.write_orders = original
        partial = self.counts()
        self.assertEqual(partial["orders"], 1)  # only the first committed batch survived
        code, out = self.apply("--resume")
        self.assertEqual(code, 0, out)
        final = self.counts()
        self.assertEqual(final["orders"], 4)
        self.assertEqual(final["payments"], 3)
        code, out = self.verify()
        self.assertTrue(json.loads(out)["balances_ok"], out)

    def test_payments_are_not_replayed(self):
        self.apply()
        code, out = self.apply()
        self.assertEqual(json.loads(out)["payments"]["inserted"], 3)
        con = sqlite3.connect(self.db)
        try:
            self.assertEqual(con.execute("SELECT count(*) FROM payments").fetchone()[0], 3)
        finally:
            con.close()

    def test_rollback_restores_backup(self):
        backup = self.root / "before.sqlite"
        code, out = self.run_cli("apply", "--bundle", str(self.bundle), "--db", str(self.db),
                                 "--apply", "--backup", str(backup), "--cutoff", "2026-12-09",
                                 "--balance-entity-base", "9000000", "--package", str(self.package))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.counts()["orders"], 4)
        code, out = self.run_cli("rollback", "--bundle", str(self.bundle), "--db", str(self.db),
                                 "--backup", str(backup), "--cutoff", "2026-12-09",
                                 "--package", str(self.package))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.counts()["orders"], 0)

    def test_plan_infers_mapping_without_tenant(self):
        cfg = operational.mapping.load(None)
        self.assertEqual(cfg["schema"], 1)
        self.assertNotIn("tenant", json.dumps(cfg))
        found = sources.discover(self.bundle)
        self.assertIn("orders", found)
        self.assertIn("customers", found)


if __name__ == "__main__":
    unittest.main()
