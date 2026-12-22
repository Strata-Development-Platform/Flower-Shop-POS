from io import StringIO
import json
from pathlib import Path
import sqlite3
import unittest

from app import customer_accounts, financials, receivables
from src import import_receivable_balances, import_verified_invoice_tax

SCHEMA = Path(__file__).resolve().parents[1] / "src" / "schema.sql"


class FinanceTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA.read_text())
        self.db.execute("ALTER TABLE orders ADD COLUMN is_draft INTEGER NOT NULL DEFAULT 0")
        self.db.executemany("INSERT INTO customers(customer_id,name,email) VALUES (?,?,?)", [
            (1, "Sample Buyer", "sample@example.test"),
            (2, "Sample Buyer", "other@example.test"),
            (3, "Duplicate Buyer", "duplicate@example.test"),
        ])

    def tearDown(self):
        self.db.close()

    def order(self, entity_id, **kwargs):
        fields = {"entity_id": entity_id, "increment_id": str(1000 + entity_id), "customer_id": 1,
                  "created_at": "2026-11-11 14:00:00", "grand_total": 100, "tax": 7, "source": "archive",
                  **kwargs}
        self.db.execute("INSERT INTO orders (" + ",".join(fields) + ") VALUES (" +
                        ",".join("?" for _ in fields) + ")", tuple(fields.values()))

    def export(self, order_id, amount, tax, table="report_sales_tax"):
        self.db.execute(f"INSERT INTO {table}(data) VALUES (?)", (json.dumps({
            "Order #": order_id, "Order Date": "11/11/2026", "Grand Total": amount, "Tax": tax,
        }),))

    def test_ticket_lookup_matches_full_ledger_for_duplicate_and_ambiguous_tax_references(self):
        for eid, ref in enumerate(("900001-FSN-Web", "900001-HA", "900002", "900002 (copy)",
                                   "900003-HA", "900004", "A-5", "900005"), 1):
            self.order(eid, increment_id=ref)
        for ref in ("900001", "900001-ha", "900002", "900003", "A-5", 900005):
            self.export(ref, "100", "6.25")
        self.db.execute("INSERT INTO report_sales_tax(data) VALUES(?)",
                        (r'{"Order #":"\u003900004","Tax":"6.25","Grand Total":"100"}',))
        directory = receivables.CustomerDirectory()
        full = financials.OrderReferenceIndex.from_database(self.db)
        full.tax_rows = full.read_tax(self.db)
        for eid, ref in self.db.execute("SELECT entity_id,increment_id FROM orders ORDER BY entity_id"):
            scoped = directory.ticket_references(self.db, ref)
            expected = financials.OrderLedger(self.db, entity_id=eid, reference_index=full)
            actual = financials.OrderLedger(self.db, entity_id=eid, reference_index=scoped)
            self.assertEqual(actual.entries, expected.entries)
            key = financials.order_reference(ref)
            self.assertEqual(scoped.tax_rows.get(key), full.tax_rows.get(key))
            if eid == 1:
                self.assertEqual(set(scoped.by_id), {1, 2})

    def test_page_buyer_lookup_matches_shared_merged_and_previous_contacts(self):
        self.db.execute("INSERT INTO customers(customer_id,name,email) VALUES(4,'Another','other@example.test')")
        self.db.execute("CREATE TABLE customer_contact_versions(id INTEGER PRIMARY KEY, customer_id,profile)")
        self.db.execute("INSERT INTO customer_contact_versions VALUES(1,1,?)",
                        (json.dumps({"email": "previous@example.test"}),))
        for eid, email in enumerate((" OTHER@example.test ", "previous@example.test", "duplicate@example.test",
                                     "stranger@example.test", None), 1):
            self.order(eid, customer_id=None, customer_email=email)
        customer_accounts.merge(self.db, 1, 3)
        customer_accounts.link_order(self.db, 5, 1)
        ledger = financials.OrderLedger(self.db)
        full = customer_accounts.Accounts(self.db, ledger)
        page = customer_accounts.Accounts(self.db, ledger, lookup_only=True)
        self.assertEqual(page.order_accounts, full.order_accounts)
        self.assertTrue(page.profiles[page.order_accounts[1]]["ambiguous_email"])
        self.assertEqual(page.order_accounts[2], "customer:1")
        self.assertEqual(page.order_accounts[3], "customer:1")
        self.assertEqual(page.order_accounts[5], "customer:1")

    def test_commonly_ordered_items_use_distinct_orders_and_linked_customer_history(self):
        self.order(1)
        self.order(2, customer_id=3, created_at="2026-11-12 14:00:00")
        self.order(3, status="Cancelled")
        self.order(4, customer_id=2)
        self.order(5, is_draft=1)
        self.order(6)
        self.db.execute("INSERT INTO catalog(fn_id,sku,name,price) VALUES ('7','LILY','Catalog lilies',45)")
        self.db.executemany("""INSERT INTO order_items(entity_id,name,variant,sku,qty,price,voided)
            VALUES (?,?,?,?,?,?,?)""", [
            (1, "Old lilies", "Pink", "LILY", 4, 25, 0), (1, "Old lilies", "Pink", "LILY", 1, 25, 0),
            (2, "Old lilies", "Pink", "LILY", 1, 30, 0), (4, "Old lilies", "Pink", "LILY", 1, 30, 0),
            (1, "Custom bouquet", "", None, 1, 29, 0), (2, "custom  bouquet", "", None, 1, 35, 0),
            (1, "Single order", "", None, 2, 5, 0), (1, "Single order", "", None, 3, 5, 0),
            (6, "Single order", "", None, 1, 5, 1), (3, "Single order", "", None, 1, 5, 0),
            (5, "Single order", "", None, 1, 5, 0),
        ])
        customer_accounts.merge(self.db, 1, 3)
        ledger = financials.OrderLedger(self.db)
        accounts = customer_accounts.Accounts(self.db, ledger)
        rows = accounts.commonly_ordered("customer:1", ledger)
        self.assertEqual([(row["name"], row["order_count"], row["price"], row["price_source"]) for row in rows],
                         [("Catalog lilies", 2, 45, "Catalog price"), ("custom bouquet", 2, 35, "Last ordered price")])
        self.assertEqual(rows[0]["variant"], "Pink")

    def test_vendor_invoice_amounts_use_stripe_minor_units_and_separate_balance(self):
        raw = {"object": "invoice", "currency": "usd", "total": 10999,
               "amount_due": 11999, "amount_paid": 4000, "amount_remaining": 7999,
               "date": 1700000000, "post_payment_credit_notes_amount": 0}
        row = financials.vendor_invoice({"total": 11999, "amount_paid": 4000, "raw": json.dumps(raw)})
        self.assertEqual((row["total"], row["amount_due"], row["amount_paid"], row["amount_remaining"]),
                         (109.99, 119.99, 40, 79.99))
        self.assertEqual(row["date"], "2023-11-14")
        self.assertEqual(financials.vendor_invoice({"total": 109.99})["total"], 109.99)

    def test_archive_reports_are_evidence_and_amendments_are_never_summed(self):
        self.order(1, increment_id="105-HA", base_grand_total=100, grand_total=90, grand_total_reported=180, tax=0)
        self.export("105 (House Account)", "$180.00", "$12.60")
        self.export("105-HA", "$100.00", "$7.00")
        self.export("105-HA", "$100.00", "$7.00")
        ledger = financials.OrderLedger(self.db)
        entry = ledger.entries[1]
        self.assertEqual((entry["invoice_total"], entry["tax"]), (10000, 700))
        self.assertEqual(financials.summarize(ledger.entries.values())["billed"], 10000)
        checks = ledger.export_checks("2026-11-11", "2026-11-11")[-1]
        self.assertEqual((checks["rows"], checks["duplicate_rows"], checks["different_totals"]), (3, 2, 1))
        self.assertTrue(entry["house"])

    def test_verified_charge_report_repairs_only_unknown_tax_on_matching_invoice(self):
        self.order(1, tax=None, tax_reported=6)
        self.order(2, tax=None)
        self.order(3, tax=5)
        columns = "Order #,Order Date,Transaction Type,Grand Total,Tax\n"
        charge_export = StringIO(columns + "1001,11/11/2026,Sale,100,0\n"
                                 "1002,11/12/2026,Sale,100,7\n"
                                 "1003,11/11/2026,Sale,100,7\n"
                                 "1001,11/11/2026,Refund,100,6\n")
        ledger = financials.OrderLedger(self.db)
        planned, unresolved = import_verified_invoice_tax.plan_reviews(ledger, charge_export)
        self.assertEqual((list(planned), unresolved), ([1], 1))
        import_verified_invoice_tax.save_reviews(self.db, planned, "test")
        verified = financials.OrderLedger(self.db)
        self.assertEqual([entry["tax"] for entry in verified.entries.values()], [0, None, 500])
        self.assertEqual(verified.entries[1]["tax_source"], "Verified imported invoice export")
        self.assertIsNone(self.db.execute("SELECT tax FROM orders WHERE entity_id=1").fetchone()[0])
        self.db.execute("UPDATE orders SET grand_total=105 WHERE entity_id=1")
        self.assertIsNone(financials.OrderLedger(self.db, 1).entries[1]["tax"])
        payments_export = StringIO(columns + "1001,11/11/2026,House Account Payment,100,7\n")
        with self.assertRaisesRegex(ValueError, "House Account Charges"):
            import_verified_invoice_tax.plan_reviews(ledger, payments_export)

    def test_fsn_web_tax_uses_only_matching_archived_totals(self):
        note = ("Captured amount of $129.47 online.\nOrder Totals\nEdit\nGrand Total $129.47 "
                "Subtotal $111.00 Delivery Charge $10.00 Total Tax $8.47 (7%) $8.47 Cancel OK")
        for eid in range(1, 9):
            ref = f"{1000 + eid}-FSN-Web" if eid != 4 else "1004"
            self.order(eid, increment_id=ref, tax=0 if eid == 7 else None, subtotal=111,
                       delivery_charge=10, grand_total=129.47, base_grand_total=129.47)
        self.db.executemany("INSERT INTO notes(entity_id,kind,text,source) VALUES(?,'Store Note',?,?)", [
            (1, note, "archive"), (2, note.replace("$8.47", "$8.46"), "archive"),
            (3, note, "clone"), (4, note, "archive"), (5, note, "archive"),
            (6, note, "archive"), (6, note.replace("$129.47", "$128.47"), "archive"),
            (7, note, "archive"), (8, note.replace("$111.00", "$112.00"), "archive"),
        ])
        self.export("1005-FSN-Web", "$129.47", "$0.00")
        ledger = financials.OrderLedger(self.db)
        self.assertEqual(ledger.entries[1]["tax_source"], "Captured FSN-Web order totals")
        self.assertEqual(ledger.entries[5]["tax_source"], "Matching archive tax row")
        self.assertNotIn("Invoice tax is unknown", ledger.entries[1]["flags"])
        self.assertEqual([ledger.entries[eid]["tax"] for eid in range(1, 9)],
                         [847, None, None, None, 0, None, 0, None])
        self.assertEqual(financials.summarize(ledger.entries.values())["tax"], 847)
        self.assertEqual(financials.OrderLedger(self.db, 1).entries[1]["tax"], 847)
        self.assertIsNone(self.db.execute("SELECT tax FROM orders WHERE entity_id=1").fetchone()[0])

    def test_tax_from_exact_signed_adjustments_and_split_tender(self):
        for eid in range(1, 5):
            self.order(eid, tax=None, base_grand_total=100, total_paid=100)
        header = "Order #,Order Date,Transaction Type,Grand Total,Tax,Payment Method\n"
        source = StringIO(header +
            "1001,11/11/2026,Sale,110,7.20,Cash\n"
            "1001,11/12/2026,Adjustment,-10,-0.70,Cash\n"
            "1001,11/12/2026,Refund,-1,-0.07,Cash\n"
            "1002,11/11/2026,Sale,40,2.60,Check\n"
            "1002,11/11/2026,Sale,60,3.90,House Account\n"
            "1003,11/11/2026,Sale,110,7.20,Cash\n"
            "1003,11/12/2026,Adjustment,-10,,Cash\n"
            "1004,11/11/2026,Sale,40,2.60,Cash\n"
            "1004,11/11/2026,Sale,60,3.90,Cash\n")
        planned, unresolved = import_verified_invoice_tax.plan_reviews(financials.OrderLedger(self.db), source)
        self.assertEqual({eid: row[-1] for eid, row in planned.items()}, {1: 650, 2: 650})
        self.assertEqual(unresolved, 2)

    def test_keeps_channel_suffix_and_rejects_ambiguous_report_reference(self):
        self.order(1, increment_id="101", tax=5)
        self.order(2, increment_id="101-HA", tax=6)
        self.export("101", "$100.00", "$9.99")
        ledger = financials.OrderLedger(self.db)
        self.assertEqual([entry["tax"] for entry in ledger.entries.values()], [500, 600])
        self.assertEqual(financials.summarize(ledger.entries.values())["invoices"], 2)

    def test_counts_payment_header_or_capture_once(self):
        self.order(1, total_paid=50, total_refunded=15)
        self.order(2, total_paid=None)
        self.order(3)
        self.db.executemany("INSERT INTO payments(entity_id,method,amount,raw) VALUES (?,?,?,?)", [
            (1, "online", 50, "Captured amount of $50.00 online"),
            (1, "online", 50, "Captured amount of $50.00 online"),
            (2, "online", 90, "Authorized amount of $90.00 online"),
            (2, "online", 30, "Captured amount of $30.00. Online transaction"),
        ])
        ledger = financials.OrderLedger(self.db)
        totals = financials.summarize(ledger.entries.values())
        self.assertEqual((totals["payments"], totals["refunds"], totals["known_due"]), (8000, 1500, 12000))
        self.assertIsNone(ledger.entries[3]["due"])
        self.assertIn("Duplicate archived payment entry", ledger.entries[1]["flags"])
        self.assertIn("Payment entry needs review", ledger.entries[2]["flags"])

    def test_archived_capture_punctuation_does_not_flag_a_recorded_payment(self):
        self.order(1, grand_total=1234.56, total_paid=1234.56)
        self.db.execute("INSERT INTO payments(entity_id,method,raw) VALUES (1,'online',?)",
                        ("Captured amount of $1,234.56.",))
        entry = financials.OrderLedger(self.db).entries[1]
        self.assertEqual((entry["tender_paid"], entry["due"], entry["flags"]), (123456, 0, []))

    def test_legacy_statement_verification_survives_capture_parser_update(self):
        self.order(1, payment_method_print="House Account", total_paid=100)
        self.db.execute("INSERT INTO payments(entity_id,method,raw) VALUES (1,'online',?)",
                        ("Captured amount of $100.00.",))
        legacy = financials.OrderLedger(self.db, capture_pattern=financials.LEGACY_CAPTURE)
        previous = receivables.Receivables(self.db, legacy).invoice(1)
        receivables.save_review(self.db, 1, 2500, previous["evidence"], "Fixture statement", "2026-11-12")

        def current_invoice():
            return receivables.Receivables(self.db, financials.OrderLedger(self.db)).invoice(1)

        self.assertEqual(current_invoice()["open_balance"], 2500)
        self.assertNotEqual(current_invoice()["evidence"], previous["evidence"])
        self.db.execute("UPDATE orders SET total_paid=50 WHERE entity_id=1")
        self.assertIsNone(current_invoice()["open_balance"])

    def test_customer_directory_pages_include_linked_orders_and_exclude_conflicting_duplicates(self):
        self.order(1, increment_id="1001-HA", source="clone", total_paid=25)
        self.order(2, increment_id="1002-HA", source="clone", total_paid=50, customer_id=3)
        self.order(3, increment_id="shared-ref", total_paid=100)
        self.order(4, increment_id="shared-ref", total_paid=100, customer_id=2)
        self.order(5, customer_id=None, guest_email_key="guest@example.test", customer_name="Guest Buyer",
                   total_paid=100)
        self.order(6, customer_id=None, guest_email_key="sample@example.test", total_paid=100)
        customer_accounts.merge(self.db, 1, 3)
        directory = receivables.CustomerDirectory()

        page = directory.list_page(self.db, {"q": "Sample", "pageSize": 1})
        self.assertEqual(page["total"], 2)
        row = page["rows"][0]
        self.assertEqual((row["account_key"], row["order_count"], row["known_due"]), ("customer:1", 3, 125))
        self.assertEqual(directory.list_page(self.db, {"q": "Sample", "pageSize": 1, "page": 2})["rows"][0]["order_count"], 0)
        guest = directory.list_page(self.db, {"q": "Guest"})["rows"][0]
        self.assertEqual((guest["name"], guest["order_count"]), ("Guest Buyer", 1))

        key = row["account_key"]
        scoped = directory.account_report(self.db, key)
        full = receivables.Receivables(self.db, financials.OrderLedger(self.db))
        self.assertEqual(set(scoped.ledger.entries), {1, 2, 3, 4, 6})
        self.assertEqual(scoped.accounts.detail(key, {}), full.accounts.detail(key, {}))
        self.assertEqual(scoped.customer_summary(key), full.customer_summary(key))

    def test_excludes_drafts_cancelled_voided_and_conflicting_order_numbers(self):
        self.order(1, detail_status="Cancelled", total_paid=20, total_refunded=20)
        self.order(2, is_draft=1, source="clone")
        self.order(3)
        self.db.execute("INSERT INTO order_items(entity_id,line_no,name,voided) VALUES (3,1,'Voided sample',1)")
        self.order(4, increment_id="1004", total_paid=100)
        self.order(5, increment_id="1004", total_paid=100)
        self.order(6, increment_id="1006")
        self.order(7, increment_id="1006", customer_id=2)
        self.order(8, grand_total=-10, tax=-.70)
        ledger = financials.OrderLedger(self.db)
        totals = financials.summarize(ledger.entries.values())
        self.assertEqual((totals["invoices"], totals["billed"], totals["credits"], totals["payments"], totals["refunds"]),
                         (1, 10000, 1000, 10000, 0))
        canceled = ledger.entries[1]
        self.assertEqual((canceled["kind"], canceled["paid"], canceled["refund"]), ("Cancelled", 2000, 2000))
        record = financials.ledger_record(canceled)
        self.assertEqual((record["invoice_total"], record["paid"], record["refund"], record["due"]), (None,) * 4)
        self.assertIn("Conflicting duplicate invoice reference", ledger.entries[6]["flags"])
        self.assertFalse(ledger.entries[5]["included"])

    def test_item_report_counts_one_invoice_for_repeated_item_and_applies_discount(self):
        self.order(1)
        self.order(2, is_draft=1)
        self.db.executemany("INSERT INTO order_items(entity_id,line_no,name,category,qty,price,discount,tax)"
                            " VALUES (?,?,?,'Arrangements',1,25,5,1.4)",
                            [(1, 1, "Bouquet"), (1, 2, "Bouquet"), (2, 1, "Bouquet")])
        ledger = financials.OrderLedger(self.db)
        report = financials.item_report(ledger, ledger.selection(None, None), "by-product")
        self.assertEqual((report[0]["invoices"], report[0]["items"], report[0]["merchandise"]), (1, 2, 4000))

    def test_accounts_use_buyer_ids_and_unique_email_with_reviewed_links(self):
        self.order(1)
        self.order(2, customer_id=None, guest_email_key=" SAMPLE@example.test ")
        self.order(3, customer_id=2)
        self.order(4, customer_id=3)
        self.order(5, customer_id=None)
        self.db.execute("INSERT INTO customers(customer_id,name,email) VALUES (4,'Shared Buyer','other@example.test')")
        self.order(6, customer_id=None, customer_email="OTHER@example.test")
        ledger = financials.OrderLedger(self.db)
        accounts = customer_accounts.Accounts(self.db, ledger)
        self.assertEqual(accounts.order_accounts[2], "customer:1")
        self.assertNotEqual(accounts.order_accounts[1], accounts.order_accounts[3])
        self.assertTrue(accounts.order_accounts[6].startswith("guest:"))
        self.assertEqual(accounts.detail("customer:1", {})["order_count"], 2)
        self.assertEqual(customer_accounts.merge(self.db, 1, 3), (1, 3))
        self.assertEqual(customer_accounts.link_order(self.db, 5, 3), (1, None))
        accounts = customer_accounts.Accounts(self.db, ledger)
        self.assertEqual(accounts.detail("customer:1", {})["order_count"], 4)
        self.assertIsNone(self.db.execute("SELECT customer_id FROM orders WHERE entity_id=5").fetchone()[0])
        self.assertEqual(self.db.execute("SELECT customer_id FROM orders WHERE entity_id=4").fetchone()[0], 3)

    def test_new_utc_orders_are_bucketed_by_shop_day(self):
        self.order(1, source="clone", created_at="2026-11-12 02:00:00")
        self.order(2, created_at="2026-11-12 02:00:00")
        ledger = financials.OrderLedger(self.db)
        self.assertEqual([row["entity_id"] for row in ledger.selection("2026-11-11", "2026-11-11")], [1])
        self.assertEqual([row["entity_id"] for row in ledger.selection("2026-11-12", "2026-11-12")], [2])

    def test_open_house_accounts_return_every_account_and_sort_by_numeric_balance_or_name(self):
        for index in range(300):
            cid = index + 10
            self.db.execute("INSERT INTO customers(customer_id,name,email) VALUES(?,?,?)",
                            (cid, f"Account {299-index:03}", f"account{index}@example.test"))
            self.order(cid, customer_id=cid, source="clone", total_paid=0, tax=0,
                       grand_total=(index + 1) / 100, house_account_due_date="2026-12-11")
        report = receivables.Receivables(self.db, financials.OrderLedger(self.db))
        results = report.report({"page": 9, "pageSize": 1})
        self.assertEqual((results["total"], len(results["rows"]), results["page"]), (300, 300, 1))
        self.assertTrue(results["all_accounts"])
        self.assertEqual([row["open_balance"] for row in results["rows"]], sorted(
            (row["open_balance"] for row in results["rows"]), reverse=True))
        lowest = report.report({"sort": "open_balance", "dir": "ASC"})
        self.assertEqual((lowest["rows"][0]["open_balance"], lowest["rows"][-1]["open_balance"]), (.01, 3))
        for direction in ("ASC", "DESC"):
            by_name = report.report({"sort": "name", "dir": direction})
            names = [row["name"] for row in by_name["rows"]]
            self.assertEqual(names, sorted(names, key=str.casefold, reverse=direction == "DESC"))
        filtered = report.report({"q": "Account 02", "sort": "name", "dir": "ASC"})
        self.assertEqual(len(filtered["rows"]), 10)
        self.assertTrue(all("Account 02" in row["name"] for row in filtered["rows"]))
        self.assertAlmostEqual(results["open_balance"], sum(row["open_balance"] for row in results["rows"]))

    def test_search_order_references_resolve_merged_and_explicitly_linked_buyers(self):
        self.order(1, customer_id=1)
        self.order(2, customer_id=3)
        self.order(3, customer_id=None, customer_email="guest@example.test")
        customer_accounts.merge(self.db, 1, 3)
        customer_accounts.link_order(self.db, 3, 1)
        rows = [{"entity_id": eid} for eid in (1, 2, 3)]
        customer_accounts.add_order_account_links(self.db, rows)
        self.assertEqual([row["customer_account_key"] for row in rows], ["customer:1"] * 3)
        self.assertTrue(all(row["customer_account_name"] == "Sample Buyer" for row in rows))

    def test_receivables_separate_open_balances_from_ambiguous_archive_tender(self):
        self.order(1, increment_id="1001-HA", source="clone", total_paid=35)
        self.order(2, payment_method_print="House Account", total_paid=100)
        self.order(3, increment_id="1003-HA", total_paid=None)
        self.order(4, increment_id="1004-HA", total_paid=100)
        self.order(5, increment_id="1005-HA", is_draft=1, source="clone")
        self.order(6, increment_id="1006-HA", customer_id=None, total_paid=0)
        self.order(7, increment_id="1007-HA", total_paid=10)
        report = receivables.Receivables(self.db, financials.OrderLedger(self.db))
        self.assertEqual(report.report({})["open_balance"], 65)
        self.assertEqual([r["entity_id"] for r in report.report({"view": "review"})["rows"]], [7, 6, 3, 2])
        review_page = report.report({"view": "review", "page": 2, "pageSize": 1})
        self.assertEqual((review_page["page"], len(review_page["rows"])), (2, 1))
        self.assertEqual([r["entity_id"] for r in report.statement("customer:1")], [1])

    def test_verified_receivable_survives_reload_and_reopens_on_new_evidence(self):
        self.order(1, payment_method_print="House Account", total_paid=100)
        self.order(2, increment_id="1002-HA", source="clone", total_paid=0, customer_id=3)
        customer_accounts.merge(self.db, 1, 3)
        ledger = financials.OrderLedger(self.db)
        report = receivables.Receivables(self.db, ledger)
        invoice = report.invoice(1)
        receivables.save_review(self.db, 1, 2605, invoice["evidence"], "Fixture statement", "2026-11-12")
        report = receivables.Receivables(self.db, ledger)
        self.assertEqual(report.report({})["rows"][0]["open_balance"], 126.05)
        self.assertEqual(report.invoice(1)["revision"], 1)
        self.order(3, order_type="Payment on account", total_paid=26.05)
        report = receivables.Receivables(self.db, financials.OrderLedger(self.db))
        self.assertEqual(report.report({})["open_balance"], 0)
        self.assertIn("changed", report.invoice(1)["review_reason"])
        self.assertIn("account payments", report.invoice(2)["review_reason"])
        self.assertEqual(report.statement("customer:1"), [])

    def test_receivable_verification_uses_exact_nonnegative_cents(self):
        self.assertEqual(receivables.verified_amount("0", 10000), 0)
        self.assertEqual(receivables.verified_amount("19.95", 10000), 1995)
        for value in ("-0.01", "100.01", "0.001", "NaN", "Infinity", None, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                receivables.verified_amount(value, 10000)

    def test_balance_import_matches_only_unambiguous_invoice_references(self):
        self.order(1, increment_id="102-HA", total_paid=100)
        self.order(2, increment_id="102", total_paid=100)
        self.order(3, increment_id="103-HA", total_paid=100)
        data = StringIO('Order Number,Remaining\n102,40\n102-HA,"$12.25"\n103,0.00\n103-HA,9.00\n103-HA,"1,23"\n')
        planned, errors = import_receivable_balances.prepare_import(self.db, data, "2026-11-12")
        self.assertEqual({eid: row[0] for eid, row in planned.items()}, {1: 1225, 3: 0})
        self.assertEqual(len(errors), 3)
        self.assertIn("matching house-account invoice", errors[0])
        self.assertIn("two different Remaining amounts", errors[1])
        self.assertIn("dollars and cents", errors[2])
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='receivable_reviews'").fetchone())


if __name__ == "__main__":
    unittest.main()
