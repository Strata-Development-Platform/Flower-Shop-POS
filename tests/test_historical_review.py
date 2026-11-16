import csv
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app import financials, imported_payments, historical_review, receivables, reconciliation


SCHEMA = Path(__file__).resolve().parents[1] / "src" / "schema.sql"
DAY = "2026-11-11"
NOTE = "Closed after the source evidence was exhausted."


class HistoricalReviewTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA.read_text())
        self.db.execute("ALTER TABLE orders ADD COLUMN is_draft INTEGER NOT NULL DEFAULT 0")
        self.db.execute("INSERT INTO customers(customer_id,name) VALUES (1,'Sample buyer')")
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        register = patch.object(historical_review, "REGISTER", Path(temporary.name) / "resolutions.csv")
        register.start()
        self.addCleanup(register.stop)
        self.addCleanup(historical_review.decisions.cache_clear)

    def order(self, customer_id):
        self.db.execute("""INSERT INTO orders(entity_id,increment_id,customer_id,created_at,grand_total,
            tax,payment_method_print,source) VALUES (1,'1001-HA',?,?,20,0,'House Account','archive')""",
                        (customer_id, DAY))

    def resolve(self, queue, order, reason, evidence):
        with historical_review.REGISTER.open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(("queue", "order_number", "reason", "evidence", "explanation", "resolved_on"))
            writer.writerow((queue, order, reason, evidence, NOTE, DAY))
        historical_review.decisions.cache_clear()

    def test_archived_receivable_resolution_leaves_balance_unknown_and_tracks_evidence(self):
        self.order(1)
        self.db.execute("""INSERT INTO orders(entity_id,increment_id,customer_id,created_at,grand_total,tax,
            payment_method_print,house_account_due_date,source)
            VALUES (2,'1002-HA',1,?,65,0,'House Account','2026-12-11','clone')""", (DAY,))
        ledger = financials.OrderLedger(self.db)
        ar = receivables.Receivables(self.db, ledger)
        before = ar.report({})
        invoice = ar.invoice(1)
        self.assertEqual(before["open_balance"], 65)
        self.assertEqual(before["archive_review_count"], 1)
        self.resolve("Historical receivables", invoice["increment_id"], invoice["review_reason"],
                     historical_review.receivable_evidence(invoice))

        after = ar.report({"view": "archive_resolved", "q": "1001-HA"})
        self.assertEqual((after["archive_review_count"], after["archive_resolved_count"]), (0, 1))
        resolved, = after["rows"]
        self.assertEqual((resolved["resolution_note"], resolved["open_balance"], resolved["verified_at"]),
                         (NOTE, None, None))
        self.assertEqual((after["open_balance"], after["open_invoices"]), (65, 1))
        self.assertEqual(ar.report({"view": "review"})["total"], 0)
        self.assertEqual([row["increment_id"] for row in ar.statement("customer:1")], ["1002-HA"])

        self.db.execute("UPDATE orders SET grand_total=30 WHERE entity_id=1")
        ar = receivables.Receivables(self.db, financials.OrderLedger(self.db))
        self.assertEqual(ar.report({})["archive_review_count"], 1)
        self.assertIsNone(ar.invoice(1)["open_balance"])

    def test_order_resolution_can_be_reopened_and_does_not_assign_a_buyer(self):
        self.order(None)
        flag = "Invoice buyer is unassigned"

        def state():
            ledger = financials.OrderLedger(self.db)
            report = reconciliation.Issues(self.db, ledger)
            self.assertNotIn(1, report.accounts.order_accounts)
            return next(issue for issue in report.for_order(ledger.entries[1]) if issue["flag"] == flag)

        before = state()
        self.assertEqual(before["outcome"], "open")
        self.resolve("Order reconciliation", "1001-HA", flag, before["evidence"])
        resolved = state()
        self.assertEqual((resolved["outcome"], resolved["note"], resolved["refund_classification"]),
                         ("resolved", NOTE, None))

        payload = {"outcome": "open", "note": "New document to review", "evidence": before["evidence"]}
        self.db.execute("""INSERT INTO audit_log(at,actor,tbl,row_id,field,old,new)
            VALUES (?,'owner','reconciliation','1',?,'resolved',?)""", (DAY, flag, json.dumps(payload)))
        self.assertEqual(state()["outcome"], "open")
        self.db.execute("DELETE FROM audit_log")
        self.db.execute("UPDATE orders SET grand_total=30 WHERE entity_id=1")
        self.assertEqual(state()["outcome"], "open")

    def test_payment_resolution_preserves_receipt_eligibility_and_net_activity(self):
        self.order(1)
        ledger = financials.OrderLedger(self.db)

        def row(amount):
            return {"Transaction Type": "House Account Payment", "Order Date": DAY, "Grand Total": amount,
                    "Order #": "1001-HA", "Payment Method": "Cash"}

        def pending():
            return imported_payments.report(self.db, None, None, {}, flagged_only=True)

        first, second = row("$20.00"), row("$10.00")
        imported_payments.save_snapshot(self.db, ledger, [first, first, second], DAY, DAY, "v1")
        source_key, = self.db.execute("SELECT source_key FROM imported_payment_activity WHERE requires_review=1").fetchone()
        self.assertEqual(pending()["total"], 2)
        self.resolve("Imported payment export", "1001-HA", "Identical export rows",
                     historical_review.fingerprint(source_key, 1, 1, 2))

        self.assertEqual(pending()["total"], 0)
        resolved = imported_payments.report(self.db, DAY, DAY, {"review_status": "resolved"}, flagged_only=True)
        self.assertEqual(resolved["total"], 2)
        self.assertTrue(all(row["resolution_note"] == NOTE for row in resolved["rows"]))
        self.assertIsNone(imported_payments.payment_record(self.db, source_key))
        self.assertEqual(imported_payments.report(self.db, None, None, {})["net_activity"], 10)

        imported_payments.save_snapshot(self.db, ledger, [first, first, first, second], DAY, DAY, "v2")
        self.assertEqual(pending()["total"], 3)
        self.assertEqual(imported_payments.report(self.db, None, None, {})["net_activity"], 10)
