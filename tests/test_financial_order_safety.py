import sqlite3
import unittest

import test_locations


def guided_remove(fixture,eid):
    url=f'/api/order/{eid}/removal'
    view=fixture.post(fixture.owner,url+'/preview',{})
    key=f'safety-removal-{eid:016d}'
    view=fixture.post(fixture.owner,url,{'action':'start','request_key':key,'digest':view['digest'],'reason':'Refund completed; remove ticket'})
    return fixture.owner.post(url,json={'action':'complete','request_key':key,'digest':view['digest']})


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


class CheckoutRefundWorkflowTest(unittest.TestCase):
    def test_delegated_refund_approval_is_local_revocable_and_audited(self):
        f = test_locations.LocationTest("runTest")
        self.addCleanup(f.doCleanups)
        f.setUp()
        admin, _, _ = f.add_staff("grant-admin", [], company="admin")
        cashier, cashier_id, _ = f.add_staff("counter", [(1,"sales")])
        delegate, uid, profile = f.add_staff("lead", [(1,"manager"),(f.branch,"approve_refunds")])
        self.assertIn("approve_refunds", f.get(admin,"/api/admin/staff")["extra_permissions"])
        order = f.post(f.owner, "/api/orders", {"items":[{"name":"Flowers","price":"10"}],
                                               "payment":{"method":"cash","amount":"10.70"}})
        url = f"/api/order/{order['entity_id']}"
        payment = f.get(cashier,url)["checkout_refundable"][0]
        body = dict(payment_id=payment["id"],cents=100,reason="Return",request_key="delegation-test-0001")
        credentials = dict(username="lead",password="staff permanent password")
        f.post(delegate,url+"/refund",body,403)
        f.post(cashier,url+"/refund",dict(body,admin=credentials),401)
        profile.update(id=uid,password="")
        f.post(delegate,"/api/admin/staff",profile,403)
        profile["grants"].append(dict(location_id=1,grant_name="approve_refunds"))
        f.post(admin,"/api/admin/staff",profile)
        session = f.get(delegate,"/api/staff/session")
        self.assertFalse(session["admin"])
        self.assertIn("approve_refunds",session["permissions"])
        first = f.post(delegate,url+"/refund",body)
        self.assertEqual(f.post(delegate,url+"/refund",body)["id"],first["id"])
        second = f.post(cashier,url+"/refund",dict(body,request_key="delegation-test-0002",admin=credentials))
        self.assertNotIn("approve_refunds",f.get(cashier,"/api/staff/session")["permissions"])
        self.assertEqual(delegate.request("DELETE",url,json={"confirmed":True}).status_code,403)
        profile["grants"][-1]["grant_name"]="refund_collection"
        f.post(admin,"/api/admin/staff",profile)
        f.post(delegate,url+"/refund",dict(body,request_key="delegation-test-0003"),403)
        f.post(cashier,url+"/refund",dict(body,request_key="delegation-test-0004",admin=credentials),401)
        with sqlite3.connect(f.main.DB) as db:
            self.assertEqual(db.execute("SELECT staff_id FROM checkout_refunds WHERE id=?",(second["id"],)).fetchone()[0],uid)
            self.assertIn(str(cashier_id),db.execute("SELECT new FROM audit_log WHERE field='checkout_refund' ORDER BY id DESC LIMIT 1").fetchone()[0])
            self.assertEqual(db.execute("SELECT count(*) FROM checkout_refunds WHERE payment_id=?",(payment["id"],)).fetchone()[0],2)

    def test_admin_approval_and_full_refund_allow_removal_with_accounting_history(self):
        fixture = test_locations.LocationTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        owner = fixture.owner
        cashier, cashier_id, _ = fixture.add_staff("refund-cashier", [(1, "sales")])
        order = fixture.post(owner, "/api/orders", {
            "items": [{"name": "Refund fixture", "price": "10"}],
            "payment": {"method": "cash", "amount": "10.70"},
        })
        eid = order["entity_id"]
        url = f"/api/order/{eid}"
        payment = fixture.get(cashier, url)["checkout_refundable"][0]
        self.assertFalse(fixture.get(owner, url)["can_delete"])
        fixture.post(owner, url + "/draft", {"is_draft": True}, 409)
        body = {"payment_id": payment["id"], "cents": 400, "reason": "Returned to customer",
                "request_key": "refund-partial-fixture"}
        fixture.post(cashier, url + "/refund", body, 403)
        fixture.post(cashier, url + "/refund", {**body, "admin": {
            "username": "refund-cashier", "password": "staff permanent password"}}, 401)
        approved = cashier.post(url + "/refund", json={**body, "admin": {
            "username": "admin", "password": "owner password long"}})
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertNotIn("set-cookie", approved.headers)
        self.assertFalse(fixture.get(cashier, "/api/staff/session")["admin"])
        fixture.get(cashier, "/api/admin/staff", 403)
        first = approved.json()
        with sqlite3.connect(fixture.main.DB) as db:
            self.assertEqual(db.execute("""SELECT a.username FROM checkout_refunds r JOIN staff_accounts a
                ON a.id=r.staff_id WHERE r.id=?""", (first["id"],)).fetchone()[0], "admin")
            self.assertIn(str(cashier_id), db.execute(
                "SELECT new FROM audit_log WHERE field='checkout_refund' ORDER BY id DESC LIMIT 1").fetchone()[0])
        self.assertEqual(owner.request("DELETE", url, json={"confirmed": True}).status_code, 409)
        self.assertEqual(fixture.post(owner, url + "/refund", body)["id"], first["id"])
        fixture.post(owner, url + "/refund", {**body, "cents": 401}, 409)
        fixture.post(owner, url + "/status", {"status": "Cancelled"}, 409)
        fixture.post(owner, url + "/refund", {**body, "cents": 671, "request_key": "refund-over-fixture"}, 409)
        full = {**body, "cents": 670, "request_key": "refund-remainder-fixture"}
        fixture.post(owner, url + "/refund", full)
        self.assertTrue(fixture.get(owner, url)["can_delete"])
        self.assertEqual(cashier.request("DELETE", url, json={"confirmed": True}).status_code, 403)
        self.assertEqual(owner.request("DELETE", url, json={"confirmed": True}).status_code,409)
        deleted = guided_remove(fixture,eid)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertTrue(deleted.json()["retained_for_accounting"])
        self.assertEqual(owner.request("DELETE", url, json={"confirmed": True}).status_code, 200)
        self.assertTrue(fixture.get(owner, url)["removed"])
        self.assertEqual(cashier.get(url).status_code, 404)
        fixture.post(owner, url + "/status", {"status": "Order Received"}, 403)
        self.assertTrue(fixture.post(owner, url + "/refund", full)["replayed"])
        self.assertNotIn(eid, [row["entity_id"] for row in fixture.get(owner, "/api/orders")["rows"]])
        self.assertNotIn(eid, [row["entity_id"] for row in fixture.get(cashier, "/api/search?q=" + order["increment_id"])["orders"]])
        with sqlite3.connect(fixture.main.DB) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (eid,)).fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        closeout = fixture.get(owner, "/api/collections")
        self.assertEqual(closeout["total_amount"], 0)
        self.assertCountEqual(
            [(row["activity"], row["cents"]) for row in closeout["rows"]],
            [("Checkout payment", 1070), ("Checkout refund", -400), ("Checkout refund", -670)])


    def test_order_refunds_include_house_account_collections(self):
        fixture = test_locations.LocationTest("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        owner = fixture.owner
        order = fixture.post(owner, "/api/orders", {
            "items": [{"name": "House refund fixture", "price": "20"}], "delivery_charge": "0",
            "new_customer": {"name": "House refund buyer"}, "charge_to_house_account": True,
        })
        eid = order["entity_id"]
        url = f"/api/order/{eid}"
        collection = fixture.post(owner, f"/api/collections/{eid}", {
            "request_key": "order-house-collection", "method": "cash", "amount": "10",
        })["collection_id"]
        detail = fixture.get(owner, url)
        self.assertEqual(detail["refund_collections"][0]["id"], collection)
        self.assertEqual(detail["refund_collections"][0]["remaining_cents"], 1000)
        refund = {"kind": "collection", "payment_id": collection, "cents": 1000,
                  "expected_refund_cents": 1000, "reason": "Returned house account payment",
                  "request_key": "order-house-refund"}
        fixture.post(owner, url + "/refund", {**refund, "expected_refund_cents": 999}, 409)
        delegate, _, _ = fixture.add_staff("limited", [(1,"sales"),(1,"approve_refunds")])
        fixture.post(owner,"/api/location/settings",{"manager_refund_limit":"5"})
        fixture.post(delegate,url+"/refund",refund,403)
        fixture.post(delegate,f"/api/collections/{eid}/adjustments",{
            "kind":"refund","collection_id":collection,"amount":"10","request_key":"blocked-account-refund",
            "reason":"Over limit"},403)
        first = fixture.post(owner, url + "/refund", refund)
        self.assertEqual(fixture.post(owner, url + "/refund", refund)["id"], first["id"])
        deleted = guided_remove(fixture,eid)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertTrue(fixture.post(owner, url + "/refund", refund)["replayed"])
        self.assertEqual(fixture.get(owner, "/api/collections")["total_amount"], 0)
        with sqlite3.connect(fixture.main.DB) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM invoice_adjustments WHERE entity_id=?", (eid,)).fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
