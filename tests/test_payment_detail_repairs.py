from copy import deepcopy
from pathlib import Path
import sqlite3
import unittest

from app import financials, imported_payments, payment_details as details, receipt_printing


class PaymentDetailRepairTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript((Path(__file__).parents[1] / "src/schema.sql").read_text())
        self.db.execute("ALTER TABLE payments ADD COLUMN check_number TEXT")
        self.db.execute("INSERT INTO orders(entity_id,increment_id,customer_id,grand_total,total_paid,source) VALUES(1,'1001-HA',1,100,100,'archive')")
        self.db.execute("INSERT INTO payments(id,entity_id,method,amount,source,raw) VALUES(1,1,'online',100,'archive','Captured amount of $100.00.')")
        self.db.execute("""CREATE TABLE imported_payment_activity(id INTEGER PRIMARY KEY,source_key TEXT,
            payment_date TEXT,kind TEXT,amount_cents INTEGER,order_reference TEXT,entity_id INTEGER,
            method TEXT,raw TEXT,requires_review INTEGER)""")
        self.db.execute("CREATE TABLE imported_payment_snapshot(id INTEGER PRIMARY KEY,from_day TEXT,through_day TEXT)")
        self.db.execute("INSERT INTO imported_payment_snapshot VALUES(1,'2026-11-01','2026-11-20')")
        self.db.execute("""INSERT INTO imported_payment_activity VALUES(1,?,'2026-11-17',
            'House Account Payment',10000,'1001 (House Account)',1,'Check / Money order','{}',0)""", ('a'*64,))
        self.evidence = {"format": "floranext-payment-evidence-v1", "coverage": "selected-records", "payments": [{
            "source_event_id": None, "account_source_id": "account-12", "paid_on": "2026-11-17",
            "amount": "100.00", "method": "Check / Money order", "check_number": "0077",
            "evidence_reference": "Authorized source statement with complete payment and paid-invoice sections",
            "allocations": [{"order_reference": "1001 (House Account)", "amount": "100.00"}]}]}
        self.review = {"mode": "single-receipt-statement", "source_account_id": "account-12",
                       "order_reference": "1001 (House Account)", "payment_rows": 1,
                       "paid_invoice_rows": 1, "all_pages_checked": True,
                       "note": "Compared the sole source receipt and sole paid invoice, including amount, date, method and check number."}
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def plan(self):
        return details.prepare(self.db, self.evidence, self.review)

    def apply(self, plan=None):
        plan = self.plan() if plan is None else plan
        return details.apply(self.db, plan, details.digest(plan), "reviewing-operator")

    def test_activity_indexes_avoid_full_scans_and_preserve_all_evidence(self):
        before=details.financial_digest(self.db)
        queries=[("SELECT * FROM imported_payment_activity WHERE source_key=?",('a'*64,)),
                 ("SELECT * FROM imported_payment_activity WHERE entity_id=? ORDER BY payment_date DESC,id DESC",(1,))]
        for sql,args in queries:
            self.assertTrue(any('SCAN' in row[3] for row in self.db.execute('EXPLAIN QUERY PLAN '+sql,args)))
        imported_payments.index_activity(self.db)
        imported_payments.index_activity(self.db)
        for sql,args in queries:
            plan=[row[3] for row in self.db.execute('EXPLAIN QUERY PLAN '+sql,args)]
            self.assertTrue(any('SEARCH' in detail and 'idx_imported_payment_' in detail for detail in plan),plan)
            self.assertFalse(any('TEMP B-TREE' in detail for detail in plan),plan)
        self.assertEqual(details.financial_digest(self.db),before)

    def test_apply_is_idempotent_and_preserves_original_financial_records(self):
        before = details.financial_digest(self.db)
        result = self.apply()
        self.assertEqual(result["status"], "applied")
        self.assertEqual(before, details.financial_digest(self.db))
        self.assertEqual(self.apply()["status"], "already_applied")
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit_log").fetchone()[0], 1)
        payment = self.db.execute("SELECT * FROM payments WHERE id=1").fetchone()
        self.assertEqual((payment["method"], payment["paid_at"], payment["check_number"]), ("online", None, None))
        view = details.decorate_payment(self.db, payment)
        self.assertEqual((view["method"], view["business_date"], view["check_number"]), ("Check / Money order", "2026-11-17", "0077"))

    def test_order_and_imported_activity_show_one_enriched_existing_payment(self):
        before = imported_payments.report(self.db, None, None, {})["net_activity"]
        self.apply()
        report = imported_payments.report(self.db, None, None, {})
        self.assertEqual((report["net_activity"], len(report["rows"])), (before, 1))
        self.assertEqual(report["rows"][0]["check_number"], "0077")
        event, = imported_payments.account_events(self.db, [1])
        self.assertEqual(event["check_number"], "0077")
        receipt = imported_payments.payment_record(self.db, 'a'*64)
        receipt.update(customer_name="Example buyer",increment_id="1001-HA")
        self.assertIn("Check # 0077", receipt_printing.browser_receipt({}, activity=receipt))

    def test_reverse_preserves_newer_pos_writes_and_cannot_reactivate_on_retry(self):
        result = self.apply()
        self.db.execute("INSERT INTO orders(entity_id,increment_id,total_paid,source) VALUES(2,'1002',25,'clone')")
        self.db.execute("INSERT INTO payments(entity_id,method,amount,source) VALUES(2,'cash',25,'clone')")
        self.db.commit()
        before = details.financial_digest(self.db)
        self.assertEqual(details.reverse(self.db, result["repair_key"], "operator")["status"], "reversed")
        self.assertEqual(before, details.financial_digest(self.db))
        self.assertIsNone(details.active(self.db,payment_id=1))
        self.assertEqual(details.reverse(self.db,result["repair_key"],"operator")["status"],"already_reversed")
        self.assertEqual(self.apply()["status"], "already_reversed")
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit_log").fetchone()[0], 2)

    def test_stale_plan_is_rejected_without_partial_changes(self):
        plan = self.plan()
        self.db.execute("UPDATE payments SET note='Changed by staff'")
        self.db.commit()
        before = details.financial_digest(self.db)
        with self.assertRaisesRegex(ValueError,"changed since review"):
            self.apply(plan)
        self.assertEqual(before, details.financial_digest(self.db))
        self.assertIsNone(details.active(self.db,payment_id=1))

    def test_modified_plan_digest_cannot_be_applied(self):
        plan = self.plan()
        reviewed = details.digest(plan)
        plan["evidence"]["payments"][0]["check_number"] = "999"
        with self.assertRaisesRegex(ValueError,"reviewed plan changed"):
            details.apply(self.db,plan,reviewed,"operator")

    def test_incomplete_or_ambiguous_source_statement_is_blocked(self):
        for field,value in (("payment_rows",2),("paid_invoice_rows",2),("all_pages_checked",False),
                            ("payment_rows",True),("source_account_id","other")):
            review = {**self.review,field:value}
            with self.subTest(field=field,value=value), self.assertRaises(ValueError):
                details.prepare(self.db,self.evidence,review)

    def test_financial_conflicts_cannot_be_waived_by_manual_review(self):
        for statement in ("UPDATE orders SET total_paid=90", "UPDATE payments SET check_number='wrong'",
                          "UPDATE orders SET status='canceled'", "UPDATE payments SET source='clone'"):
            self.db.execute("SAVEPOINT test_case")
            self.db.execute(statement)
            with self.subTest(statement=statement), self.assertRaises(ValueError):
                self.plan()
            self.db.execute("ROLLBACK TO test_case")
            self.db.execute("RELEASE test_case")

    def test_supplied_customer_id_mismatch_is_not_waived(self):
        self.evidence["payments"][0]["customer_source_id"] = "guessed"
        with self.assertRaisesRegex(ValueError,"customer ID conflicts"):
            self.plan()

    def test_changed_source_or_payment_hides_stale_metadata(self):
        self.apply()
        self.db.execute("UPDATE imported_payment_activity SET id=99")
        self.db.commit()
        self.assertIsNotNone(details.active(self.db,payment_id=1))
        self.db.execute("UPDATE imported_payment_activity SET payment_date='2026-11-18'")
        self.db.commit()
        self.assertIsNone(details.active(self.db,payment_id=1))

    def test_duplicate_source_report_and_modified_metadata_are_not_presented_as_verified(self):
        self.apply()
        self.db.execute("UPDATE payment_detail_repairs SET check_number='tampered'")
        self.db.commit()
        self.assertIsNone(details.active(self.db,payment_id=1))

    def test_trigger_that_changes_money_causes_total_rollback(self):
        self.db.execute(details.SCHEMA)
        self.db.execute("""CREATE TRIGGER forbidden_money_change AFTER INSERT ON payment_detail_repairs
            BEGIN UPDATE orders SET total_paid=999 WHERE entity_id=1; END""")
        self.db.commit()
        before = details.financial_digest(self.db)
        with self.assertRaisesRegex(ValueError,"Financial records changed"):
            self.apply()
        self.assertEqual(before, details.financial_digest(self.db))
        self.assertEqual(self.db.execute("SELECT count(*) FROM payment_detail_repairs").fetchone()[0],0)

    def test_competing_plan_cannot_duplicate_a_payment_link(self):
        self.apply()
        self.review["note"] += " Reviewed again."
        with self.assertRaises(sqlite3.IntegrityError):
            self.apply()
        self.assertEqual(self.db.execute("SELECT count(*) FROM payment_detail_repairs").fetchone()[0],1)
