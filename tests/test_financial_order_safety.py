import sqlite3
import unittest

import test_locations


class FinancialOrderSafetyTest(unittest.TestCase):
    def test_recorded_payment_blocks_cancellation_and_deletion_without_changing_records(self):
        fixture = test_locations.LocationTest("runTest")
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        owner = fixture.owner
        with sqlite3.connect(fixture.main.DB) as db:
            before = db.execute("SELECT method, amount FROM payments WHERE entity_id=1").fetchall()
        cancelled = owner.post("/api/order/1/status", json={"status": "Cancelled"})
        deleted = owner.request("DELETE", "/api/order/1", json={"confirmed": True})
        self.assertEqual(cancelled.status_code, 409)
        self.assertEqual(deleted.status_code, 409)
        with sqlite3.connect(fixture.main.DB) as db:
            self.assertEqual(db.execute("SELECT method, amount FROM payments WHERE entity_id=1").fetchall(), before)
            self.assertEqual(db.execute("SELECT count(*) FROM orders WHERE entity_id=1").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()


class CheckoutRefundWorkflowTest(unittest.TestCase):
    def test_partial_and_full_refund_preserve_tender_after_cancellation(self):
        fixture = test_locations.LocationTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        owner = fixture.owner
        order = fixture.post(owner, "/api/orders", {
            "items": [{"name": "Refund fixture", "price": "10"}],
            "payment": {"method": "cash", "amount": "10.70"},
        })
        eid = order["entity_id"]
        url = f"/api/order/{eid}"
        payment = fixture.get(owner, url)["checkout_refundable"][0]
        fixture.post(owner, url + "/draft", {"is_draft": True}, 409)
        body = {"payment_id": payment["id"], "cents": 400, "reason": "Returned to customer",
                "request_key": "refund-partial-fixture"}
        first = fixture.post(owner, url + "/refund", body)
        self.assertEqual(fixture.post(owner, url + "/refund", body)["id"], first["id"])
        fixture.post(owner, url + "/refund", {**body, "cents": 401}, 409)
        fixture.post(owner, url + "/status", {"status": "Cancelled"}, 409)
        fixture.post(owner, url + "/refund", {**body, "cents": 671, "request_key": "refund-over-fixture"}, 409)
        full = {**body, "cents": 670, "request_key": "refund-remainder-fixture"}
        fixture.post(owner, url + "/refund", full)
        fixture.post(owner, url + "/status", {"status": "Cancelled"})
        self.assertTrue(fixture.post(owner, url + "/refund", full)["replayed"])
        self.assertEqual(owner.request("DELETE", url, json={"confirmed": True}).status_code, 409)
        closeout = fixture.get(owner, "/api/collections")
        self.assertEqual(closeout["total_amount"], 0)
        self.assertCountEqual(
            [(row["activity"], row["cents"]) for row in closeout["rows"]],
            [("Checkout payment", 1070), ("Checkout refund", -400), ("Checkout refund", -670)])
