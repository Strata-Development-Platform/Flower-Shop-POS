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
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "migration-tools" / "floranext"
sys.path.insert(0, str(TOOLS))
import operational
from operational import sources, writers


def _schema_script(con):
    for name in ("schema.sql", "schema_writes.sql", "schema_reference.sql", "schema_proposals.sql"):
        path = ROOT / "src" / name
        if path.exists():
            con.executescript(path.read_text())


CUSTOMERS = [
    {
        "entity_id": 9001,
        "name": "Alice Example",
        "email": "alice@example.test",
        "group_id": "1",
        "billing_telephone": "555-0100",
        "billing_postcode": "29115",
        "billing_region": "SC",
        "billing_country_id": "US",
        "billing_street": "1 Example Way",
        "billing_city": "Orangeburg",
        "billing_full": "1 Example Way, Orangeburg, SC, 29115",
        "created_at": "2025-01-02 10:00:00",
    },
    {
        "entity_id": 9002,
        "name": "Bob Sample",
        "email": "bob@example.test",
        "group_id": "1",
        "billing_telephone": "555-0111",
        "billing_postcode": "29116",
        "billing_region": "SC",
        "billing_country_id": "US",
        "billing_street": "2 Example Way",
        "billing_city": "Orangeburg",
        "billing_full": "2 Example Way, Orangeburg, SC, 29116",
        "created_at": "2025-01-03 10:00:00",
    },
]

ORDERS = [
    {
        "entity_id": 1001,
        "increment_id": "1001-HA",
        "customer_id": 9001,
        "customer_email": "alice@example.test",
        "customer_name": "Alice Example",
        "customer_group": "1",
        "status": "processing",
        "created_at": "2025-02-01 09:00:00",
        "delivery_date": "2025-02-03 00:00:00",
        "delivery_status": "0",
        "delivery_type": "1",
        "order_type": "0",
        "billing_address": "1 Example Way, Orangeburg, SC, 29115",
        "shipping_address": "1 Example Way, Orangeburg, SC, 29115",
        "shipping_information": "",
        "store_name": "Example Store",
        "order_currency_code": "USD",
        "payment_method": "house account",
        "print_status": "0",
        "subtotal": "50.00",
        "shipping_and_handling": "0.00",
        "base_grand_total": "50.00",
        "grand_total": "50.00",
        "total_paid": "0.00",
        "total_refunded": "0.00",
        "billing_name": "Alice Example",
        "shipping_name": "Alice Example",
    },
    {
        "entity_id": 1002,
        "increment_id": "1002",
        "customer_id": 9002,
        "customer_email": "bob@example.test",
        "customer_name": "Bob Sample",
        "customer_group": "1",
        "status": "closed",
        "created_at": "2025-02-02 09:00:00",
        "delivery_date": "2025-02-04 00:00:00",
        "delivery_status": "1",
        "delivery_type": "1",
        "order_type": "0",
        "billing_address": "2 Example Way, Orangeburg, SC, 29116",
        "shipping_address": "2 Example Way, Orangeburg, SC, 29116",
        "shipping_information": "",
        "store_name": "Example Store",
        "order_currency_code": "USD",
        "payment_method": "cash",
        "print_status": "1",
        "subtotal": "30.00",
        "shipping_and_handling": "0.00",
        "base_grand_total": "30.00",
        "grand_total": "30.00",
        "total_paid": "30.00",
        "total_refunded": "0.00",
        "billing_name": "Bob Sample",
        "shipping_name": "Bob Sample",
    },
    {
        "entity_id": 1003,
        "increment_id": "1003",
        "customer_id": 0,
        "customer_email": "guest@example.test",
        "customer_name": "Guest Buyer",
        "customer_group": "0",
        "status": "closed",
        "created_at": "2025-02-03 09:00:00",
        "delivery_date": "2025-02-05 00:00:00",
        "delivery_status": "1",
        "delivery_type": "0",
        "order_type": "0",
        "billing_address": "3 Example Way, Orangeburg, SC, 29117",
        "shipping_address": "",
        "shipping_information": "Pickup",
        "store_name": "Example Store",
        "order_currency_code": "USD",
        "payment_method": "cash",
        "print_status": "1",
        "subtotal": "20.00",
        "shipping_and_handling": "0.00",
        "base_grand_total": "20.00",
        "grand_total": "20.00",
        "total_paid": "20.00",
        "total_refunded": "0.00",
        "billing_name": "Guest Buyer",
        "shipping_name": "Guest Buyer",
    },
]

DETAILS = [
    {
        "entity_id": 1002,
        "detail_status": "Complete",
        "tables": [
            {
                "headers": [
                    "Product",
                    "Category",
                    "Price",
                    "Qty",
                    "Subtotal",
                    "Tax",
                    "Discount",
                    "Row Total",
                ],
                "rows": [
                    [
                        "Sample Bouquet\nID: FSN-0001",
                        "Bouquets",
                        "$30.00",
                        "1",
                        "$30.00",
                        "$0.00",
                        "$0.00",
                        "$30.00",
                    ]
                ],
            },
            {
                "headers": ["Label", "Value"],
                "rows": [["Order Type", "Phone / Delivery"], ["Payment Method", "Cash"]],
            },
        ],
    }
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
            "\n".join(json.dumps(row) for row in CUSTOMERS) + "\n"
        )
        (self.bundle / "orders-grid-rows.jsonl").write_text(
            "\n".join(json.dumps(row) for row in ORDERS) + "\n"
        )
        (self.bundle / "order-details.jsonl").write_text("\n".join(json.dumps(row) for row in DETAILS) + "\n")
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
            code = operational.main([*args, "--tenant", "fixture", "--instance", "source"])
        return code, out.getvalue()

    def apply(self, *extra):
        return self.run_cli(
            "apply",
            "--bundle",
            str(self.bundle),
            "--db",
            str(self.db),
            "--apply",
            "--expected-accounts",
            "2",
            "--allow-opening-balances",
            "--cutoff",
            "2026-12-09",
            "--balance-entity-base",
            "9000000",
            "--package",
            str(self.package),
            *extra,
        )

    def verify(self):
        return self.run_cli(
            "verify",
            "--bundle",
            str(self.bundle),
            "--db",
            str(self.db),
            "--expected-accounts",
            "2",
            "--allow-opening-balances",
            "--cutoff",
            "2026-12-09",
            "--package",
            str(self.package),
        )

    def counts(self):
        con = sqlite3.connect(self.db)
        try:
            return {
                table: con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in ("customers", "catalog", "orders", "order_items", "payments")
            }
        finally:
            con.close()

    def test_imported_card_is_order_evidence_only_and_replay_safe(self):
        from app import card_display, db_schema
        with sqlite3.connect(self.db) as db:
            db.row_factory = sqlite3.Row
            db_schema.initialize(db)
        block = {"headers": ["Label", "Value"], "rows": [
            ["Card Type:", "MasterCard"], ["Credit Card Number:", "xxxx-xxxx-xxxx-0042"],
            ["Expiration Date:", "07/2031"], ["CVV:", "never-record"]]}
        detail = {"entity_id": 1002, "tables": [block]}
        (self.bundle / "order-details.jsonl").write_text(json.dumps(detail))
        for _ in range(2):
            code, out = self.apply("--resume")
            self.assertEqual(code, 0, out)
            self.assertNotIn("0042", out)
            self.assertNotIn("07/2031", out)
        self.assertEqual(self.verify()[0], 0)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT entity_id,brand,last_four,expiry FROM imported_order_cards").fetchall(),
                             [(1002, "MasterCard", "0042", "0731")])
            self.assertEqual(len(db.execute("SELECT * FROM payments").fetchall()), 3)
            self.assertEqual(card_display.payment_labels(db, 1002), {})
            self.assertEqual(list(card_display.audit_rows(db, 1002, admin=False)), [])
            card = next(card_display.audit_rows(db, 1002, admin=True))["card"]
            self.assertEqual(card, {"type": "MasterCard", "number": "xxxx-xxxx-xxxx-0042",
                                    "expiration": "07/2031", "source": "Floranext"})
            self.assertNotIn("never-record", "\n".join(db.iterdump()))
            db.execute("UPDATE imported_order_cards SET last_four='5555'")
        self.assertNotEqual(self.verify()[0], 0)

    def test_card_block_does_not_accept_raw_numbers_or_mix_cards(self):
        record = {}
        sources._order_card(record, {"credit_card": {"credit_card_number": "4"*16, "expiration_date": "01/2031"}})
        self.assertEqual(record, {"card_review": True})
        record = {}
        sources._order_card(record, {"tables": [
            {"rows": [["Credit Card Number", "xxxx-xxxx-xxxx-1234"]]},
            {"rows": [["Credit Card Number", "xxxx-xxxx-xxxx-9999"]]}]})
        self.assertEqual(record, {"card_review": True})
        record = {"payment_method_print": "Credit Card\nCard Type: VISA\nCredit Card Number: ****-****-****-0007\nExpiration Date: 13/2031"}
        sources._order_card(record, {})
        self.assertEqual(record["payment_method_print"], "Credit Card")
        self.assertEqual(record["imported_card"], ("0007", None, "Visa"))
        self.assertTrue(record["card_review"])
        raw = {"payment_method": "Credit Card\nCredit Card Number: " + "4"*16 + "\nExpiration Date: 12/2032"}
        sources._order_card(raw, {})
        self.assertEqual(raw, {"payment_method": "credit_card", "card_review": True})

    def test_plan_counts_without_writing(self):
        code, out = self.run_cli(
            "import-plan",
            "--allow-opening-balances",
            "--bundle",
            str(self.bundle),
            "--db",
            str(self.db),
            "--expected-accounts",
            "2",
            "--allow-opening-balances",
            "--cutoff",
            "2026-12-09",
            "--package",
            str(self.package),
        )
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
        _code, out = self.apply()
        self.assertEqual(json.loads(out)["payments"]["unchanged"], 3)
        con = sqlite3.connect(self.db)
        try:
            self.assertEqual(con.execute("SELECT count(*) FROM payments").fetchone()[0], 3)
        finally:
            con.close()

    def test_rollback_restores_backup(self):
        backup = self.root / "before.sqlite"
        code, out = self.run_cli(
            "apply",
            "--bundle",
            str(self.bundle),
            "--db",
            str(self.db),
            "--apply",
            "--backup",
            str(backup),
            "--expected-accounts",
            "2",
            "--allow-opening-balances",
            "--cutoff",
            "2026-12-09",
            "--balance-entity-base",
            "9000000",
            "--package",
            str(self.package),
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(self.counts()["orders"], 4)
        code, out = self.run_cli(
            "rollback",
            "--bundle",
            str(self.bundle),
            "--db",
            str(self.db),
            "--backup",
            str(backup),
            "--expected-accounts",
            "2",
            "--allow-opening-balances",
            "--cutoff",
            "2026-12-09",
            "--package",
            str(self.package),
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(self.counts()["orders"], 0)

    def test_plan_infers_mapping_without_tenant(self):
        cfg = operational.mapping.load(None)
        self.assertEqual(cfg["schema"], 1)
        self.assertNotIn("tenant", json.dumps(cfg))
        found = sources.discover(self.bundle)
        self.assertIn("orders", found)
        self.assertIn("customers", found)

    def test_zero_due_and_changed_then_zero_credit(self):
        self.assertEqual(self.apply()[0], 0)
        for amount in ("5.00", "0.00"):
            (self.bundle / "houseaccount-normalized.csv").write_text(
                f"Customer ID,Due,Credit\n9001,0,0\n9002,0,{amount}\n"
            )
            self.assertEqual(self.apply("--resume")[0], 0)
            code, out = self.verify()
            self.assertEqual(code, 0, out)
            result = json.loads(out)["balances"]
            self.assertEqual(result["target_total_due"], 0)
            self.assertEqual(result["target_total_credit"], int(float(amount) * 100))

    def test_deleted_cash_payment_fails(self):
        self.assertEqual(self.apply()[0], 0)
        with sqlite3.connect(self.db) as db:
            db.execute("DELETE FROM payments WHERE entity_id=1002")
        self.assertNotEqual(self.verify()[0], 0)
        self.assertNotEqual(self.apply("--resume")[0], 0)

    def test_local_edits_protected(self):
        self.assertEqual(self.apply()[0], 0)
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE customers SET name='Local change' WHERE customer_id=9001")
        self.assertNotEqual(self.apply()[0], 0)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(
                db.execute("SELECT name FROM customers WHERE customer_id=9001").fetchone()[0], "Local change"
            )

    def test_unmapped_local_invoice_never_reviewed(self):
        self.assertEqual(self.apply()[0], 0)
        with sqlite3.connect(self.db) as db:
            cols = [r[1] for r in db.execute("pragma table_info(orders)")]
            changes = {"entity_id": "7077", "increment_id": "'7077-HA'", "source": "'local'"}
            db.execute(
                "INSERT INTO orders SELECT "
                + ",".join(changes.get(x, x) for x in cols)
                + " FROM orders WHERE entity_id=1001"
            )
        self.apply()
        with sqlite3.connect(self.db) as db:
            self.assertIsNone(db.execute("SELECT * FROM receivable_reviews WHERE entity_id=7077").fetchone())

    def test_rollback_resume_and_automatic_backup(self):
        code, out = self.apply()
        self.assertEqual(code, 0)
        backup = json.loads(out)["backup"]["backup"]
        self.assertTrue(Path(backup).is_file())
        code, _ = self.run_cli(
            "rollback",
            "--bundle",
            str(self.bundle),
            "--db",
            str(self.db),
            "--backup",
            backup,
            "--package",
            str(self.package),
        )
        self.assertEqual(code, 0)
        self.assertEqual(self.apply("--resume")[0], 0)
        self.assertEqual(self.verify()[0], 0)

    def test_old_order_numbers_preserved_and_sequence_advanced(self):
        # A duplicated historical order number must survive untouched on BOTH orders,
        # be recorded immutably, and never be reused by the local numbering sequence.
        with (self.bundle / "orders-grid-rows.jsonl").open("a") as f:
            f.write("\n" + json.dumps(dict(ORDERS[0], entity_id=889, increment_id="1001-HA")) + "\n")
        self.assertEqual(self.apply()[0], 0)
        with sqlite3.connect(self.db) as db:
            numbers = sorted(
                db.execute(
                    "SELECT entity_id, increment_id FROM orders WHERE increment_id='1001-HA'"
                ).fetchall()
            )
            archived = sorted(
                db.execute(
                    "SELECT entity_id, source_order_number FROM imported_order_numbers"
                    " WHERE entity_id IN (889,1001)"
                ).fetchall()
            )
            seq = dict(db.execute("SELECT name, next FROM seq"))
        self.assertEqual(numbers, [(889, "1001-HA"), (1001, "1001-HA")])
        self.assertEqual(archived, [(889, "1001-HA"), (1001, "1001-HA")])
        self.assertGreaterEqual(seq["increment_id"], 9000001)
        self.assertGreaterEqual(seq["entity_id"], 9000001)

    def test_exact_invoice_and_no_synthetic_order(self):
        (self.bundle / "invoice-remaining.csv").write_text("Order Number,Remaining\n1001-HA,50.00\n")
        self.assertEqual(self.apply()[0], 0)
        self.assertEqual(self.counts()["orders"], 3)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(
                db.execute("SELECT balance_cents FROM receivable_reviews WHERE entity_id=1001").fetchone()[0],
                5000,
            )
        (self.bundle / "invoice-remaining.csv").write_text("Order Number,Remaining\n1001-HA,49.99\n")
        self.assertNotEqual(self.apply()[0], 0)

    def test_date_and_scope(self):
        code, out = self.apply("--scope", "orders", "--from-day", "2025-02-02", "--through-day", "2025-02-02")
        self.assertEqual(code, 0, out)
        counts = self.counts()
        self.assertEqual((counts["orders"], counts["payments"], counts["catalog"]), (1, 1, 0))

    def test_ambiguous_reference_resolves_to_first_candidate(self):
        # Original importer behaviour: a duplicated increment base is resolved to an
        # exact amount match or the first candidate, never a hard stop.
        with (self.bundle / "orders-grid-rows.jsonl").open("a") as f:
            f.write("\n" + json.dumps(dict(ORDERS[0], entity_id=888, increment_id="1001-Web")) + "\n")
        self.assertEqual(self.apply()[0], 0)
        self.assertEqual(self.counts()["orders"], 5)  # four imported + one opening balance
        with sqlite3.connect(self.db) as db:
            payments = dict(db.execute("SELECT entity_id, count(*) FROM payments GROUP BY entity_id"))
        self.assertEqual(payments, {1001: 1, 1002: 1, 1003: 1})

    def test_missing_control_or_wrong_count_fails(self):
        self.assertNotEqual(self.apply("--expected-accounts", "3")[0], 0)
        (self.bundle / "houseaccount-normalized.csv").write_text("Customer ID,Due,Credit\n9001,,0\n")
        self.assertNotEqual(self.apply()[0], 0)

    def test_existing_local_customer_collision(self):
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT INTO customers(customer_id,name) VALUES(9001,'Unrelated')")
        self.assertNotEqual(self.apply()[0], 0)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(
                db.execute("SELECT name FROM customers WHERE customer_id=9001").fetchone()[0], "Unrelated"
            )

    def test_installed_schema_private_draft_and_proposal(self):
        from PIL import Image

        from app import db_schema

        with sqlite3.connect(self.db) as db:
            db.row_factory = sqlite3.Row
            db_schema.initialize(db)
        Image.new("RGB", (8, 8), "green").save(self.bundle / "flower.png")
        draft = {
            "shop": {"name": "Test"},
            "collections": [{"id": "a", "name": "Seasonal"}, {"id": "b", "name": "Spring", "parent_id": "a"}],
            "products": [
                {
                    "sku": "FSN-0001",
                    "category_ids": ["a", "b"],
                    "description": "Spring flowers",
                    "sizes": [{"name": "Large", "price": "65.00"}],
                    "photo_file": "flower.png",
                }
            ],
            "pages": [{"title": "About", "description": "Local florist"}],
            "redirects": [{"old": "/old.html", "new": "/about"}],
        }
        (self.bundle / "storefront-draft.json").write_text(json.dumps(draft))
        proposal = {
            "entity_id": 77,
            "title": "Event",
            "sections": [
                {"name": "Ceremony", "items": [{"name": "Roses", "qty": 2, "price": "25", "row_total": "50"}]}
            ],
            "images": [{"file": "flower.png", "title": "Roses"}],
            "payments": [{"amount": "10", "method": "cash", "paid_on": "2025-01-01"}],
        }
        (self.bundle / "proposals.jsonl").write_text(json.dumps(proposal))
        self.assertEqual(self.apply()[0], 0)
        self.assertEqual(self.apply("--resume")[0], 0)
        self.assertEqual(self.verify()[0], 0)
        with sqlite3.connect(self.db) as db:
            saved, published = db.execute("SELECT draft,published FROM storefront").fetchone()
            self.assertIsNone(published)
            saved = json.loads(saved)
            self.assertEqual(saved["products"][0]["category_ids"], ["a", "b"])
            self.assertEqual(saved["products"][0]["sizes"][0]["price"], "65.00")
            self.assertEqual(saved["redirects"], draft["redirects"])
            for table in (
                "storefront_photos",
                "proposal_items",
                "proposal_sections",
                "proposal_images",
                "proposal_payments",
            ):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 1)
            db.execute("DELETE FROM storefront_photos")
        self.assertNotEqual(self.verify()[0], 0)

    def test_late_fees_separate_from_invoice(self):
        (self.bundle / "late-fees.json").write_text(
            json.dumps([{"customer_id": 9001, "charge_date": "2025-04-01", "remaining": "5.00"}])
        )
        (self.bundle / "invoice-remaining.csv").write_text("Order Number,Remaining\n1001-HA,45.00\n")
        self.assertEqual(self.apply()[0], 0)
        self.assertEqual(self.verify()[0], 0)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT remaining_cents FROM imported_late_fees").fetchone()[0], 500)

    def test_missing_historical_receipt_in_refresh(self):
        self.assertEqual(self.apply()[0], 0)
        (self.bundle / "report-sales-full-history.csv").write_text(
            "\n".join(line for line in SALES_CSV.splitlines() if "1002" not in line)
        )
        self.assertNotEqual(self.verify()[0], 0)
        self.assertNotEqual(self.apply()[0], 0)
        self.assertEqual(self.counts()["payments"], 3)

    def test_opening_balance_requires_explicit_opt_in(self):
        code, _ = self.run_cli(
            "apply", "--bundle", str(self.bundle), "--db", str(self.db), "--expected-accounts", "2", "--apply"
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(self.counts()["orders"], 0)

    def test_local_catalog_and_missing_order_item(self):
        self.assertEqual(self.apply()[0], 0)
        with sqlite3.connect(self.db) as db:
            db.execute("DELETE FROM order_items WHERE entity_id=1002")
            db.execute("UPDATE catalog SET price=321")
        self.assertNotEqual(self.verify()[0], 0)
        self.assertNotEqual(self.apply("--resume")[0], 0)

    def test_dated_activity_and_audit_batches(self):
        flags = ("--payment-coverage", "2025-01-01", "2025-12-31")
        self.assertEqual(self.apply(*flags)[0], 0)
        self.assertEqual(self.apply(*flags)[0], 0)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(
                db.execute("SELECT entity_id,amount_cents FROM imported_payment_activity").fetchall(),
                [(1001, 1000)],
            )
        with sqlite3.connect(self.package / "progress" / "ledger.sqlite") as db:
            areas = {r[0] for r in db.execute("SELECT area FROM batches")}
            self.assertTrue({"orders", "payments", "reports", "customers", "catalog"} <= areas)

    def test_backup_tamper_blocks_restore(self):
        code, out = self.apply()
        self.assertEqual(code, 0)
        backup = json.loads(out)["backup"]["backup"]
        with sqlite3.connect(backup) as db:
            db.execute("CREATE TABLE tampered(x)")
        code, _ = self.run_cli(
            "rollback",
            "--bundle",
            str(self.bundle),
            "--db",
            str(self.db),
            "--backup",
            backup,
            "--package",
            str(self.package),
        )
        self.assertNotEqual(code, 0)
        self.assertEqual(self.counts()["orders"], 4)

    def test_switch_to_invoice_detail_and_pay_off(self):
        self.assertEqual(self.apply()[0], 0)
        detail = self.bundle / "invoice-remaining.csv"
        detail.write_text("Order Number,Remaining\n1001-HA,50\n")
        self.assertEqual(self.apply()[0], 0)
        self.assertEqual(self.verify()[0], 0)
        detail.write_text("Order Number,Remaining\n1001-HA,0\n")
        (self.bundle / "houseaccount-normalized.csv").write_text(
            "Customer ID,Due,Credit\n9001,0,0\n9002,0,0\n"
        )
        self.assertEqual(self.apply()[0], 0)
        self.assertEqual(self.verify()[0], 0)

    def test_reject_other_shop_and_older_cutoff(self):
        self.assertEqual(self.apply()[0], 0)
        self.assertNotEqual(self.apply("--cutoff", "2025-12-09")[0], 0)
        self.assertNotEqual(
            operational.main(
                [
                    "verify",
                    "--bundle",
                    str(self.bundle),
                    "--db",
                    str(self.db),
                    "--tenant",
                    "wrong",
                    "--instance",
                    "source",
                    "--expected-accounts",
                    "2",
                    "--allow-opening-balances",
                    "--cutoff",
                    "2026-12-09",
                ]
            ),
            0,
        )

    def test_refresh_item_descriptions_on_installed_schema_preserves_payments(self):
        from app import db_schema

        with sqlite3.connect(self.db) as db:
            db.row_factory = sqlite3.Row
            db_schema.initialize(db)
        path = self.bundle / "order-details.jsonl"
        table = json.loads(json.dumps(DETAILS[0]))
        product = table["tables"][0]["rows"][0]
        product[0] = "Item"
        path.write_text(json.dumps(table))
        code, out = self.apply()
        self.assertEqual(code, 0, out)
        with sqlite3.connect(self.db) as db:
            payments = db.execute("SELECT * FROM payments ORDER BY id").fetchall()
            original = db.execute("SELECT id,name FROM order_items WHERE entity_id=1002").fetchone()
            self.assertEqual(original[1], "Item")

        product[0] = "Item\r\n  Iris bouquet\r\nBlue ribbon\r\nTall vase"
        structured = {"entity_id": 1003, "items": [
            {"name": "Item", "description": "Amaryllis", "recipe": "Red pot",
             "variant": "Large", "qty": 1, "price": 20, "row_total": 20}
        ]}
        path.write_text(json.dumps(table) + "\n" + json.dumps(structured))
        for _ in range(2):
            code, out = self.apply("--resume")
            self.assertEqual(code, 0, out)
        code, out = self.verify()
        self.assertEqual(code, 0, out)
        self.assertTrue(json.loads(out)["balances_ok"])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT * FROM payments ORDER BY id").fetchall(), payments)
            self.assertEqual(db.execute("SELECT id,name,recipe,qty,row_total FROM order_items "
                                        "WHERE entity_id=1002").fetchall(),
                             [(original[0], "Iris bouquet", "Blue ribbon\nTall vase", 1, 30)])
            self.assertEqual(db.execute("SELECT name,recipe,variant,row_total FROM order_items "
                                        "WHERE entity_id=1003").fetchall(),
                             [("Amaryllis", "Red pot", "Large", 20)])

    def test_structured_capture_preserves_ticket_and_private_notes(self):
        detail = {
            "entity_id": 1002,
            "sender": {"lines": ["Buyer", "555-0101"], "email": "buyer@example.test"},
            "recipient": {"lines": ["Recipient", "Room 12", "555-0102"]},
            "card_message_detail": "With love\nFrom everyone",
            "delivery_instructions": "Call first",
            "order_type": "Delivery",
            "fsn_number": "W-42",
            "notes": [{"ts": "Dec 2, 2026", "kind": "Store Note", "text": "Keep cool"}],
            "items": [
                {
                    "name": "Roses",
                    "variant": "Large",
                    "sku": "R",
                    "qty": "1",
                    "price": "$30.00",
                    "row_total": "30.00",
                }
            ],
        }
        (self.bundle / "order-details.jsonl").write_text(json.dumps(detail))
        self.assertEqual(self.apply()[0], 0)
        self.assertEqual(self.apply("--resume")[0], 0)
        with sqlite3.connect(self.db) as db:
            row = db.execute(
                "SELECT recipient_lines,sender_email,card_message,fsn_number FROM orders WHERE entity_id=1002"
            ).fetchone()
            self.assertEqual(json.loads(row[0]), detail["recipient"]["lines"])
            self.assertEqual(row[1:], ("buyer@example.test", detail["card_message_detail"], "W-42"))
            self.assertEqual(
                db.execute("SELECT variant,price FROM order_items WHERE entity_id=1002").fetchall(),
                [("Large", 30)],
            )
            self.assertEqual(
                db.execute("SELECT text FROM notes WHERE entity_id=1002").fetchall(), [("Keep cool",)]
            )
            db.execute("DELETE FROM notes WHERE entity_id=1002")
        self.assertNotEqual(self.verify()[0], 0)

    def test_archive_and_allocator_verified(self):
        self.assertEqual(self.apply()[0], 0)
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE imported_order_numbers SET source_order_number='wrong' WHERE entity_id=1002")
            db.execute("UPDATE seq SET next=1 WHERE name='increment_id'")
        code, out = self.verify()
        self.assertNotEqual(code, 0)
        self.assertIn("historical_number", json.loads(out)["mismatches"])
        self.assertIn("number_sequence", json.loads(out)["mismatches"])

    def test_repeated_reports_survive_resume_and_unmatched_is_visible(self):
        path = self.bundle / "report-sales-full-history.csv"
        row = SALES_CSV.splitlines()[1]
        path.write_text(SALES_CSV.rstrip() + "\n" + row + "\n" + row.replace("1002", "88888") + "\n")
        self.assertEqual(self.apply()[0], 0)
        self.assertEqual(self.apply("--resume")[0], 0)
        code, out = self.verify()
        self.assertEqual(code, 0, out)
        coverage = json.loads(out)["coverage"]
        self.assertEqual(coverage["repeated_report_rows"], 1)
        self.assertIn("unmatched", [e["reason"] for e in coverage["payment_exceptions"]])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM report_sales").fetchone()[0], 5)
            self.assertEqual(db.execute("SELECT count(*) FROM payments").fetchone()[0], 4)

    def test_explicit_suffix_beats_same_base_and_amount(self):
        orders = [
            {"entity_id": 1, "increment_id": "1002-Web", "grand_total": 30},
            {"entity_id": 2, "increment_id": "1002-HA", "grand_total": 45},
        ]
        path = self.bundle / "report-sales-full-history.csv"
        path.write_text(SALES_CSV.replace(",1002,", ",1002-HA,"))
        payments = list(
            sources.payment_records({"sales": path}, {"1002": orders}, {"payment_method_map": {}})
        )
        self.assertEqual(payments[0]["entity_id"], 2)

    def test_assumed_settled_is_distinguished_from_verified_control(self):
        (self.bundle / "houseaccount-normalized.csv").write_text("Customer ID,Due,Credit\n9002,0,10\n")
        code, out = self.apply("--expected-accounts", "1")
        self.assertEqual(code, 0, out)
        report = json.loads(out)["verification"]
        self.assertEqual(report["coverage"]["assumed_zero_accounts"], [9001])
        self.assertIn("assumed_zero_accounts", report["review_areas"])

    def test_ordinal_refresh_cannot_swap_products(self):
        path = self.bundle / "products-from-grid.csv"
        path.write_text("Name,Price\nRose,30\nLily,45\n")
        code, out = self.apply()
        self.assertEqual(code, 0, out)
        self.assertEqual(len(json.loads(out)["verification"]["coverage"]["ordinal_skus"]), 2)
        path.write_text("Name,Price\nLily,45\nRose,30\n")
        self.assertNotEqual(self.apply("--resume")[0], 0)

    def test_private_coverage_report(self):
        self.assertEqual(self.apply()[0], 0)
        report = self.root / "coverage.json"
        code, _ = self.run_cli(
            "verify",
            "--bundle",
            str(self.bundle),
            "--db",
            str(self.db),
            "--expected-accounts",
            "2",
            "--cutoff",
            "2026-12-09",
            "--allow-opening-balances",
            "--json",
            str(report),
        )
        self.assertEqual(code, 0)
        result = json.loads(report.read_text())
        self.assertEqual(result["coverage"]["history"]["orders"], 3)
        self.assertEqual(result["coverage"]["opening_balance_accounts"], [9001])
        self.assertFalse(result["coverage"]["draft_supplied"])


if __name__ == "__main__":
    unittest.main()
