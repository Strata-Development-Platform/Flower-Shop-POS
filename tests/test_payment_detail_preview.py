"""Payment evidence is advisory and can never become a second receipt."""
from copy import deepcopy
from pathlib import Path
import sqlite3
import tempfile
import unittest

from app import backup_restore
from src import preview_payment_details as preview
from zipfile import ZipFile
import io


class PaymentDetailPreviewTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "pos.sqlite"
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript((Path(__file__).parents[1] / "src/schema.sql").read_text())
        self.db.execute("ALTER TABLE payments ADD COLUMN check_number TEXT")
        self.db.execute("CREATE TABLE imported_customer_ids(source_id INTEGER PRIMARY KEY, customer_id INTEGER)")
        self.db.execute("INSERT INTO imported_customer_ids VALUES (50,1)")
        self.db.execute("INSERT INTO orders(entity_id,increment_id,customer_id,grand_total,total_paid,source) VALUES (1,'1001-HA',1,100,100,'archive')")
        self.db.execute("INSERT INTO payments(id,entity_id,method,amount,source) VALUES (1,1,'online',100,'archive')")
        self.db.commit()
        self.evidence = {"format": preview.FORMAT, "coverage": "selected-records", "payments": [{
            "source_event_id": "receipt-10", "account_source_id": "account-12", "customer_source_id": "50", "paid_on": "2026-11-17",
            "amount": "100.00", "method": "Check", "check_number": "0077",
            "evidence_reference": "Authorized source receipt view",
            "allocations": [{"order_reference": "1001 (House Account)", "amount": "100.00"}]}]}

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def result(self, evidence=None):
        self.db.commit()
        return preview.run(self.path, self.evidence if evidence is None else evidence)["results"][0]

    def test_readonly_repeatable_preview_preserves_every_database_byte(self):
        before = self.path.read_bytes()
        first = preview.run(self.path, self.evidence)
        self.assertEqual(first, preview.run(self.path, self.evidence))
        self.assertEqual(first["counts"], {"confident_candidate": 1})
        self.assertEqual(first["database_changes"], 0)
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(first["results"][0]["proposed_details"]["check_number"], "0077")

    def test_no_native_receipt_id_requires_manual_review(self):
        self.evidence["payments"][0]["source_event_id"] = None
        self.assertEqual(self.result()["status"], "needs_review")

    def test_source_account_cannot_be_guessed_from_amount_or_name(self):
        self.evidence["payments"][0]["customer_source_id"] = "51"
        self.assertIn("Source account", self.result()["reasons"][0])

    def test_account_profile_id_cannot_substitute_for_source_customer_id(self):
        self.evidence["payments"][0]["account_source_id"] = "50"
        del self.evidence["payments"][0]["customer_source_id"]
        self.assertEqual(self.result()["status"], "needs_review")

    def test_existing_payment_report_is_matched_without_importing_it_again(self):
        self.db.execute("""CREATE TABLE imported_payment_activity(id INTEGER PRIMARY KEY,entity_id INTEGER,
            source_key TEXT,payment_date TEXT,kind TEXT,amount_cents INTEGER,method TEXT,requires_review INTEGER)""")
        self.db.execute("""INSERT INTO imported_payment_activity VALUES
            (1,1,'source-hash','2026-11-17','House Account Payment',10000,'Check',0)""")
        self.assertEqual(self.result()["existing_report_source_key"], "source-hash")
        self.db.execute("UPDATE imported_payment_activity SET payment_date='2026-11-18'")
        self.assertEqual(self.result()["status"], "needs_review")

    def test_bare_reference_cannot_choose_between_channel_variants(self):
        self.db.execute("INSERT INTO orders(entity_id,increment_id,source) VALUES (2,'1001','archive')")
        self.assertNotIn("payment_id", self.result())

    def test_existing_check_and_timestamp_are_never_overwritten(self):
        self.db.execute("UPDATE payments SET check_number='0099',paid_at='2026-11-17T01:00:00Z'")
        self.assertEqual(len(self.result()["reasons"]), 2)

    def test_pos_payments_and_orders_are_protected(self):
        self.db.execute("UPDATE orders SET source='clone'")
        self.db.execute("UPDATE payments SET source='clone'")
        self.assertEqual(self.result()["status"], "needs_review")
        self.assertTrue(any("protected" in reason for reason in self.result()["reasons"]))

    def test_missing_payment_is_not_a_request_to_post_money(self):
        self.db.execute("DELETE FROM payments")
        self.assertEqual(self.result()["status"], "missing_payment")
        self.assertEqual(self.db.execute("SELECT count(*) FROM payments").fetchone()[0], 0)

    def test_refunds_and_cancellations_require_reconciliation(self):
        self.db.execute("UPDATE orders SET status='canceled',total_refunded=100")
        self.assertEqual(len(self.result()["reasons"]), 2)

    def test_duplicate_receipt_and_two_receipts_for_one_target_are_blocked(self):
        self.evidence["payments"].append(deepcopy(self.evidence["payments"][0]))
        self.assertEqual(self.result()["status"], "needs_review")
        self.evidence["payments"][1]["source_event_id"] = "receipt-11"
        self.assertTrue(any("same payment" in reason for reason in self.result()["reasons"]))

    def test_multiple_archive_rows_are_not_silently_combined(self):
        self.db.execute("INSERT INTO payments(entity_id,method,amount) VALUES(1,'online',100)")
        self.assertNotIn("payment_id", self.result())

    def test_allocations_must_be_complete_and_amounts_exact(self):
        for amount in ("100.001", "NaN", "-1", "0", None):
            invalid = deepcopy(self.evidence)
            invalid["payments"][0]["amount"] = amount
            with self.subTest(amount=amount), self.assertRaises(ValueError):
                preview.run(self.path, invalid)
        self.evidence["payments"][0]["amount"] = "110"
        with self.assertRaisesRegex(ValueError, "allocations"):
            self.result()

    def test_multiple_invoice_allocations_need_review_even_with_exact_sum(self):
        event = self.evidence["payments"][0]
        event["amount"] = "200"
        event["allocations"].append({"order_reference": "1002-HA", "amount": "100"})
        self.assertEqual(self.result()["status"], "needs_review")

    def test_state_fingerprint_detects_intervening_payment_or_order_changes(self):
        first = self.result()["expected_state_sha256"]
        self.db.execute("UPDATE orders SET total_paid=90")
        self.assertNotEqual(first, self.result()["expected_state_sha256"])
        second = self.result()["expected_state_sha256"]
        self.db.execute("UPDATE payments SET note='Staff checked receipt'")
        self.assertNotEqual(second, self.result()["expected_state_sha256"])


class LegacyEmptyGiftCardBackupTest(unittest.TestCase):
    def test_empty_reference_table_restores_without_inventing_gift_card_balances(self):
        db = sqlite3.connect(":memory:")
        try:
            db.execute("CREATE TABLE gift_cards(id INTEGER PRIMARY KEY,code TEXT,amount REAL,balance REAL)")
            details = {"columns": ["id", "name", "description", "status", "created_at"], "rows": 0}
            for data, rows, okay in ((b"", 0, True), (b'[1,"old","reference","active",null]\n', 0, False),
                                    (b'[1,"old","reference","active",null]\n', 1, False)):
                with self.subTest(rows=rows, data=data), io.BytesIO() as stream:
                    with ZipFile(stream, "w") as archive:
                        archive.writestr("data/gift_cards.jsonl", data)
                    with ZipFile(stream) as archive:
                        details["rows"] = rows
                        if okay:
                            backup_restore.restore_rows(db, archive, "gift_cards", details, {})
                        else:
                            with self.assertRaises(backup_restore.BackupError):
                                backup_restore.restore_rows(db, archive, "gift_cards", details, {})
            self.assertEqual(db.execute("SELECT count(*) FROM gift_cards").fetchone()[0], 0)
        finally:
            db.close()
