"""Daily activity follows collection dates rather than original invoice dates."""
from contextlib import closing
import unittest
from unittest.mock import patch

import test_locations


class RecordedActivityTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.enterContext(patch.object(self.main, "now_iso", return_value="2026-11-21T02:00:00+00:00"))

    def order(self, **extra):
        return self.pos.post(self.owner, "/api/orders", {"payment_method": "cash", "delivery_charge": "0",
            "new_customer": {"name": "Daily Buyer"}, "items": [{"name": "Flowers", "price": "100"}], **extra})["entity_id"]

    def report(self, day="2026-11-20", **params):
        from urllib.parse import urlencode
        return self.pos.get(self.owner, "/api/reports/recorded-activity?" + urlencode({"from": day, "to": day, **params}))

    def test_today_collections_on_old_invoices_are_present_once_with_check_reference(self):
        with patch.object(self.main, "now_iso", return_value="2026-10-01T16:00:00+00:00"):
            eid = self.order(charge_to_house_account=True, payment_method="house_account")
        payment = {"method": "check", "amount": "25", "check_number": "00123", "request_key": "daily-older-invoice-payment"}
        self.pos.post(self.owner, f"/api/collections/{eid}", payment)
        self.pos.post(self.owner, f"/api/collections/{eid}", payment)
        data = self.report(pageSize=1)
        self.assertEqual(data["totals"], {"payments": 25, "refunds": 0, "net_payments": 25, "store_credit_used": 0})
        self.assertEqual(data["total"], 1)
        self.assertEqual((data["rows"][0]["entity_id"], data["rows"][0]["check_number"]), (eid, "00123"))
        self.assertEqual(self.report("2026-11-21")["total"], 0)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE invoice_collections SET location_id=? WHERE entity_id=?", (self.pos.branch, eid))
        self.assertEqual(self.report()["total"], 0)
        self.pos.post(self.owner, "/api/staff/location", {"location_id": self.pos.branch})
        self.assertEqual(self.report()["totals"]["payments"], 25)

    def test_pos_payments_against_imported_tickets_use_paid_at_and_ignore_imported_headers(self):
        eid = self.order(payment={"method": "cash", "amount": "107"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET source='archive',created_at='2026-10-01' WHERE entity_id=?", (eid,))
            db.execute("UPDATE payments SET paid_at='2026-11-21T02:00:00+00:00' WHERE entity_id=?", (eid,))
            db.execute("UPDATE orders SET total_paid=99999 WHERE entity_id=1")
        report = self.report()
        self.assertEqual((report["total"], report["totals"]["payments"]), (1, 107))
        self.assertEqual(report["rows"][0]["entity_id"], eid)
        self.assertEqual(self.report("2026-10-01")["total"], 0)

    def test_refunds_are_dated_when_returned_and_remain_after_ticket_cancellation(self):
        with patch.object(self.main, "now_iso", return_value="2026-10-01T16:00:00+00:00"):
            eid = self.order(payment={"method": "cash", "amount": "107"})
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.pos.post(self.owner, f"/api/order/{eid}/refund", {"payment_id": detail["checkout_refundable"][0]["id"],
            "cents": 10700, "reason": "Refunded today", "request_key": "daily-old-ticket-refund"})
        self.pos.post(self.owner, f"/api/order/{eid}/status", {"status": "Cancelled"})
        data = self.report()
        self.assertEqual((data["totals"]["payments"], data["totals"]["refunds"], data["totals"]["net_payments"]), (0, 107, -107))

    def test_overpayment_is_counted_once_and_credit_use_is_separate_from_new_cash(self):
        body = {"payment_method": "cash", "new_customer": {"name": "Credit Buyer"}, "delivery_charge": 0,
                "items": [{"name": "Flowers", "price": "10"}], "payment": {"method": "cash", "amount": "50"},
                "allow_store_credit": True, "store_credit_cents": 3930, "request_key": "daily-overpay-credit-key"}
        created = self.pos.post(self.owner, "/api/orders", body)
        cid = self.pos.get(self.owner, f"/api/order/{created['entity_id']}")["customer_id"]
        eid = self.order(customer_id=cid, new_customer=None, charge_to_house_account=True, payment_method="house_account",
                         items=[{"name": "Flowers", "price": "10"}])
        self.pos.post(self.owner, f"/api/collections/{eid}", {"method": "store_credit", "amount": "10.70", "request_key": "daily-use-credit-payment"})
        report = self.report()
        self.assertEqual((report["totals"]["payments"], report["totals"]["net_payments"], report["totals"]["store_credit_used"]), (50, 50, 10.7))
        self.assertEqual(report["total"], 3)

    def test_activity_requires_reports_permission_and_valid_dates(self):
        seller, _, _ = self.pos.add_staff("daily-sales-worker", [(1, "sales")])
        self.pos.get(seller, "/api/reports/recorded-activity", 403)
        self.pos.get(self.owner, "/api/reports/recorded-activity?from=not-a-date", 400)
