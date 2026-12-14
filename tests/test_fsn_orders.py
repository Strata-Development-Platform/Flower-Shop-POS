"""FSN inbox, fulfillment, and provider settlement integration using vendor API fixtures."""
from contextlib import closing
import json
import os
import unittest
from unittest.mock import patch

import test_locations
from app import fsn, fsn_orders, fsn_workspace, financials


def incoming(order_id, **fields):
    return {
        "id": order_id, "type": "R", "status": "Pending", "currency": "USD",
        "orderValue": "100.00", "payOut": "80.00", "deliveryCharge": "10.00",
        "taxes": [{"label": "Sales tax", "amount": "5.00"}],
        "sender": {"name": "Sample Florist", "phoneNumber": "8035550100"},
        "recipient": {"firstName": "Sample", "lastName": "Recipient", "attention": "Reception",
                      "address": "12 Main Street", "city": "Sample City", "state": "SC", "zip": "29115"},
        "products": [{"name": "Flowers", "description": "One dozen roses", "price": "90.00"}],
        "dateDelivery": "2026-11-18", "datePlaced": "2026-11-17",
        "cardMessage": "Thinking of you\nFrom our family",
        **fields,
    }


class FsnOrdersTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.enterContext(patch.dict(os.environ, {"POS_FSN_PRODUCTION_API_TOKEN": "fixture-production-token",
                                                  "POS_FSN_DEVELOPMENT_API_TOKEN": "fixture-dev-token"}))
        self.queue, self.remote, self.calls = {}, {}, []
        self.fail_accept, self.fail_delivery = False, False
        self.enterContext(patch.object(fsn, "call_fsn", side_effect=self.vendor))
        self.pos.post(self.owner, "/api/settings", {"fsn_enabled": True, "fsn_environment": "production"})

    def vendor(self, environment, operation, parameters, **kwargs):
        self.calls.append((environment, operation, {key: value for key, value in parameters.items() if key != "__token"}))
        key = parameters.get("orderId")
        if operation == fsn.INCOMING_ORDERS:
            return {"orders": list(self.queue.values())}
        if operation == fsn_orders.GET_ORDER:
            return {"order": {"id": key, "status": self.remote[key]}}
        if operation in (fsn_orders.ACCEPT, fsn_orders.REJECT):
            self.queue.pop(key)
            self.remote[key] = "Processing" if operation == fsn_orders.ACCEPT else "Problem"
            if self.fail_accept:
                raise fsn.ResponseError("The vendor response was lost.")
            return {"orderId": key}
        if operation == fsn_orders.DELIVER:
            self.remote[key] = "Complete"
            if self.fail_delivery:
                raise fsn.ResponseError("The vendor response was lost.")
            return ["Deliver Confirmed"]
        self.fail(f"Unexpected FSN operation {operation}")

    def discover(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE fsn_worker SET next_poll=0")
        fsn_orders.tick(self.main)

    def retry(self):
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE fsn_orders SET retry_at=0")
        fsn_orders.tick(self.main)

    def inbox(self):
        return self.pos.get(self.owner, "/api/fsn/inbox")

    def decide(self, key, action="accept", status=200, **fields):
        row = next(row for row in self.inbox()["rows"] if row["order_id"] == key)
        return self.pos.post(self.owner, f"/api/fsn/inbox/{key}/decision",
                             {"environment": "production", "revision": row["revision"], "action": action, **fields}, status)

    def test_phone_cancel_removes_offers_and_cancels_accepted_ticket_locally(self):
        self.queue.update({key: incoming(key) for key in ("5401", "5402")})
        self.discover()
        self.decide("5402")
        fsn_orders.tick(self.main)
        calls = len(self.calls)
        for row in self.inbox()["rows"]:
            path = "/api/fsn/inbox/" + row["order_id"] + "/phone-cancel"
            body = {"environment": "production", "revision": row["revision"], "confirmed": True}
            self.pos.post(self.owner, path, body)
            self.pos.post(self.owner, path, body)
        self.assertEqual(len(self.calls), calls)
        self.discover()
        self.assertEqual(self.inbox()["rows"], [])
        self.assertEqual(self.inbox()["alerts"], [])
        with closing(self.main.get_db()) as db:
            status = db.execute("SELECT detail_status FROM orders WHERE fsn_number='5402'").fetchone()[0]
            self.assertEqual(status, "Cancelled")
        history = fsn_workspace.read_history(self.main.get_db, "production", None, "540", 1)
        self.assertEqual([row["state"] for row in history["rows"]], ["phone_cancelled"] * 2)

    def test_selected_acceptance_status_returns_saved_ticket_even_outside_the_inbox_limit(self):
        self.queue['5500']=incoming('5500')
        self.discover()
        self.decide('5500')
        endpoint='/api/fsn/inbox?review_order=5500'
        pending=self.pos.get(self.owner,endpoint)['review_order']
        self.assertEqual((pending['state'],pending['entity_id']),('accepting',None))
        fsn_orders.tick(self.main)
        with closing(self.main.get_rw()) as db,db:
            details=db.execute("SELECT details FROM fsn_orders WHERE order_id='5500'").fetchone()[0]
            db.executemany("""INSERT INTO fsn_orders(environment,order_id,details,received_at)
                VALUES('production',?,?,'2099-01-01')""",[(str(6000+i),details) for i in range(151)])
        calls=len(self.calls)
        response=self.pos.get(self.owner,endpoint)
        self.assertEqual(len(response['rows']),150)
        self.assertNotIn('5500',{row['order_id'] for row in response['rows']})
        selected=response['review_order']
        self.assertEqual((selected['state'],selected['revision']),('accepted',1))
        self.assertIsInstance(selected['entity_id'],int)
        ticket=self.pos.get(self.owner,f"/api/order/{selected['entity_id']}")
        self.assertEqual(ticket['fsn_number'],'5500')
        self.assertEqual(self.owner.get(f"/print/{selected['entity_id']}/ticket?format=current").status_code,200)
        self.assertEqual(len(self.calls),calls)
        alerts=self.pos.get(self.owner,endpoint+'&alerts=1')
        self.assertEqual(alerts['rows'],[])
        self.assertEqual(alerts['review_order'],selected)

    def test_selected_acceptance_status_respects_location_environment_and_fsn_permissions(self):
        self.queue['5600']=incoming('5600')
        self.discover();self.decide('5600');fsn_orders.tick(self.main)
        endpoint='/api/fsn/inbox?review_order=5600'
        self.assertEqual(self.pos.get(self.owner,endpoint)['review_order']['state'],'accepted')
        other,_,_=self.pos.add_staff('fsn-review-other',[(self.pos.branch,'sales')])
        self.assertIsNone(self.pos.get(other,endpoint)['review_order'])
        driver,_,_=self.pos.add_staff('fsn-review-driver',[(1,'driver')])
        self.pos.get(driver,endpoint,403)
        self.pos.get(self.owner,'/api/fsn/inbox?review_order=not-an-id',400)
        self.assertIsNone(self.pos.get(self.owner,'/api/fsn/inbox?review_order=999999')['review_order'])
        self.pos.post(self.owner,'/api/settings',{'fsn_environment':'development'})
        self.assertIsNone(self.pos.get(self.owner,endpoint)['review_order'])

    def test_directory_search_uses_the_configured_fsn_network(self):
        route = "/api/fsn/florists/search"
        self.pos.post(self.owner, route, {"city": "Orangeburg"}, 400)
        self.pos.post(self.owner, route, {"postal": "not a postal code"}, 400)
        self.assertEqual(self.calls, [])
        florist = {"id": 123, "name": "Sample Florist", "city": "Halifax", "state": "NS", "zip": "B3H 2Y9",
                   "contact": "Operations", "phoneNumber": "9025550100", "blocked": False,
                   "preferred": True, "other": "not shown"}
        with patch.object(fsn, "call_fsn", return_value={"searchResult": [florist, {"name": "invalid result"}]}) as request:
            result = self.pos.post(self.owner, route, {"postal": "b3h 2y9", "amount": "75.5"})
        request.assert_called_once_with("production", fsn_workspace.FIND_FLORISTS,
                                        {"zip": "B3H", "orderAmount": "75.50", "__token": "fixture-production-token"})
        self.assertEqual(result["rows"], [{"id": "123", "name": "Sample Florist", "city": "Halifax", "state": "NS",
                                           "zip": "B3H 2Y9", "contact": "Operations", "phoneNumber": "9025550100",
                                           "address": "", "blocked": False, "preferred": True}])
        self.pos.post(self.owner, "/api/settings", {"fsn_enabled": False})
        self.pos.post(self.owner, route, {"city": "Orangeburg", "state": "SC"}, 409)

    def test_directory_preserves_every_result_and_deduplicates_without_unblocking(self):
        florists = [{"id": index, "name": f"Florist {index}"} for index in range(1, 151)]
        florists += [{"id": 4, "blocked": True}, {"name": "missing id"}, {"id": 151, "preferred": True}]
        with patch.object(fsn, "call_fsn", return_value={"searchResult": florists}) as vendor:
            result = self.pos.post(self.owner, "/api/fsn/florists/search",
                                   {"city": "Orangeburg", "state": "sc", "postal": "29115-1234", "amount": "69.13"})
        self.assertEqual(len(result["rows"]), 151)
        self.assertEqual(result["rows"][-1]["id"], "151")
        self.assertTrue(result["rows"][3]["blocked"])
        self.assertFalse(result["truncated"])
        self.assertEqual(vendor.call_args.args[2], {"city": "Orangeburg", "state": "SC", "zip": "29115",
                                                    "orderAmount": "69.13", "__token": "fixture-production-token"})

    def test_provider_history_searches_local_and_archived_orders_in_scope(self):
        self.queue["4400"] = incoming("4400")
        self.discover()
        self.decide("4400")
        fsn_orders.tick(self.main)
        with closing(self.main.get_rw()) as db, db:
            db.executemany("""INSERT INTO orders(entity_id,increment_id,channel_suffix,fsn_number,
                shipping_name,created_at,selling_location_id,source) VALUES (?,?,?,?,?,?,?,'archive')""", (
                (101, "100001-FSN-Web", "FSN-Web", "200001", "Émilie Sample", "2025-01-01", 1),
                (102, "100002-FSN-In", "FSN-In", "200002", "Other location", "2025-01-01", self.pos.branch),
                (103, "100003", None, None, "Ordinary customer", "2025-01-01", 1),
            ))
        entry = "/api/fsn/history"
        rows = self.pos.get(self.owner, entry)["rows"]
        self.assertEqual([row["order_id"] for row in rows], ["4400", "200001"])
        self.assertEqual(self.pos.get(self.owner, entry + "?q=sample+recipient")["rows"][0]["order_id"], "4400")
        self.assertEqual(self.pos.get(self.owner, entry + "?q=%C3%A9MILIE")["rows"][0]["reference"], "100001-FSN-Web")
        self.assertEqual(self.pos.get(self.owner, entry + "?q=200002")["rows"], [])
        self.pos.post(self.owner, "/api/settings", {"fsn_environment": "development"})
        self.assertEqual(self.pos.get(self.owner, entry)["rows"], [])

    def test_notifications_work_without_fsn_and_both_inboxes_use_the_saved_shop_settings(self):
        self.pos.post(self.owner, "/api/settings", {"fsn_enabled": False, "fsn_alert_sound": "garden-chimes",
                                                    "fsn_alert_volume": "standard", "fsn_alert_enabled": False})
        cashier, _, _ = self.pos.add_staff("notifications", [(1, "sales")])
        settings = {r["key"]: r for r in self.pos.get(self.owner, "/api/settings")}
        self.assertEqual(dict(settings["fsn_alert_sound"]["options"]), fsn.ALERT_SOUNDS)
        for route in ("/api/staff/session", "/api/register/context"):
            self.assertEqual(self.pos.get(cashier, route)["order_sounds"], fsn.ALERT_SOUNDS)
        self.assertEqual(settings["fsn_alert_sound"]["value"], "garden-chimes")
        self.assertEqual(settings["fsn_alert_volume"]["percent"], 14)
        self.assertEqual(settings["fsn_alert_enabled"]["value"], "0")
        for key in ("order_alert_web", "order_alert_wire"):
            self.assertEqual(settings[key]["value"], "1")
            self.pos.post(cashier, "/api/settings", {key: False}, 403)
            self.pos.post(self.owner, "/api/settings", {key: "sometimes"}, 400)
        self.assertFalse(self.pos.get(cashier, "/api/web-orders?alerts=true")["alert_enabled"])
        changes = {"fsn_alert_enabled": True, "fsn_alert_sound": "double-bell", "fsn_alert_volume": 37,
                   "order_alert_web": True, "order_alert_wire": False}
        saved = self.pos.post(self.owner, "/api/settings", changes)["notifications"]
        self.assertEqual(saved, dict(alert_enabled=True, alert_sound="double-bell", alert_volume="37",
                                     alert_volume_percent=37, alert_web_enabled=True, alert_wire_enabled=False))
        self.assertFalse(self.inbox()["enabled"])
        for route in ("/api/web-orders?alerts=true", "/api/fsn/inbox?alerts=1"):
            result = self.pos.get(cashier, route)
            self.assertEqual({k: result[k] for k in saved}, saved)
        self.assertEqual(self.calls, [])
        self.pos.post(self.owner, "/api/settings", {"fsn_enabled": True, "fsn_environment": "production"})
        self.queue["4099"] = incoming("4099")
        self.discover()
        wire = self.inbox()
        self.assertEqual({k: wire[k] for k in saved}, saved)
        self.assertEqual(wire["alerts"], [{"order_id": "4099", "revision": 1}])

    def test_saved_notification_sound_is_applied_to_the_inbox(self):
        route = "/api/settings/fsn"
        self.assertEqual(self.pos.get(self.owner, route)["alert_sound"], "order-received")
        self.assertTrue(self.pos.get(self.owner, route)["alert_enabled"])
        self.assertEqual((self.inbox()["alert_enabled"], self.inbox()["alert_sound"]), (True, "order-received"))
        self.assertEqual(self.pos.get(self.owner, route)["alert_volume"], "loud")
        self.assertEqual(self.inbox()["alert_volume"], "loud")
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_volume": "extreme"}, 400)
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_sound": "unknown"}, 400)
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_sound": ["urgent"]}, 400)
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_sound": "urgent"})
        self.assertEqual(self.pos.get(self.owner, route)["alert_sound"], "urgent")
        self.assertEqual(self.pos.get(self.owner, "/api/fsn/inbox?alerts=1")["alert_sound"], "urgent")
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_volume": "standard"})
        self.assertEqual(self.pos.get(self.owner, route)["alert_volume"], "standard")
        self.assertEqual(self.inbox()["alert_volume"], "standard")
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_sound": "shop-alarm", "fsn_alert_volume": "maximum"})
        self.assertEqual((self.inbox()["alert_sound"], self.inbox()["alert_volume"]), ("shop-alarm", "maximum"))

    def test_all_alert_styles_and_precise_volume_are_saved_and_shared(self):
        route='/api/settings/fsn'
        for sound in ('counter-bell','double-bell','door-chime','garden-chimes','youve-got-order','order-received','attention-order'):
            self.pos.post(self.owner,'/api/settings',{'fsn_alert_sound':sound,'fsn_alert_volume':37})
            settings=self.pos.get(self.owner,route)
            self.assertIn(sound,settings['alert_sounds'])
            self.assertEqual((settings['alert_sound'],settings['alert_volume_percent']),(sound,37))
            self.assertEqual((self.inbox()['alert_sound'],self.inbox()['alert_volume_percent']),(sound,37))
        for value in (0,1,55,99,100,'0','37','100'):
            self.pos.post(self.owner,'/api/settings',{'fsn_alert_volume':value})
            self.assertEqual(self.pos.get(self.owner,route)['alert_volume_percent'],int(value))
        for value in (-1,101,1.5,True,None,{},[], 'louder','NaN','55.5'):
            self.pos.post(self.owner,'/api/settings',{'fsn_alert_volume':value},400)
        for legacy,percent in (('standard',14),('loud',55),('maximum',100)):
            self.pos.post(self.owner,'/api/settings',{'fsn_alert_volume':legacy})
            self.assertEqual(self.pos.get(self.owner,route)['alert_volume_percent'],percent)

    def test_admin_alert_choices_are_shared_by_users_and_survive_new_sessions_and_migration(self):
        first, _, _ = self.pos.add_staff("wire-alert-first", [(1, "sales")])
        second, _, _ = self.pos.add_staff("wire-alert-second", [(1, "sales")])
        route = "/api/fsn/inbox?alerts=1"
        for client in (first, second):
            self.assertTrue(self.pos.get(client, route)["alert_enabled"])
            self.assertEqual(self.pos.get(client, route)["alert_sound"], "order-received")
            self.pos.post(client, "/api/settings", {"fsn_alert_enabled": False}, 403)
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_enabled": "invalid"}, 400)
        self.queue["4510"] = incoming("4510")
        self.discover()
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_enabled": False, "fsn_alert_sound": "bell", "fsn_alert_volume": "standard"})
        with closing(self.main.get_rw()) as db, db:
            self.main.db_schema.initialize(db)
            self.main.db_schema.initialize(db)
        fresh = self.pos.client()
        self.assertEqual(fresh.post("/login", data={"username": "wire-alert-first", "password": "staff permanent password"}).status_code, 303)
        for client in (first, second, fresh):
            saved = self.pos.get(client, route)
            self.assertEqual((saved["alert_enabled"], saved["alert_sound"], saved["alert_volume"]), (False, "bell", "standard"))
            self.assertEqual(saved["alerts"], [{"order_id": "4510", "revision": 1}])
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_enabled": True})
        for client in (first, second, fresh):
            self.assertTrue(self.pos.get(client, route)["alert_enabled"])
            self.assertEqual(self.pos.get(client, route)["alert_sound"], "bell")

    def test_approval_alerts_create_one_order_and_delivery_sync_survives_lost_response(self):
        self.queue["4100"] = incoming("4100")
        self.discover()
        alerts = self.inbox()["alerts"]
        self.assertEqual(alerts, [{"order_id": "4100", "revision": 1}])
        self.pos.post(self.owner, "/api/fsn/acknowledge", {"environment": "production", "alerts": alerts})
        self.discover()
        self.assertEqual(self.inbox()["alerts"], [])
        self.assertEqual(self.inbox()["rows"][0]["state"], "pending")

        self.fail_accept = True
        self.decide("4100")
        self.decide("4100", status=409)
        fsn_orders.tick(self.main)
        self.assertEqual(self.inbox()["rows"][0]["state"], "accepting")
        self.assertIsNone(self.inbox()["rows"][0]["entity_id"])
        self.retry()
        row = self.inbox()["rows"][0]
        self.assertEqual(row["state"], "accepted")
        eid = row["entity_id"]
        order = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual(order["card_message"], "Thinking of you\nFrom our family")
        self.assertEqual(order["financial"]["kind"], financials.WIRE_ORDER)
        self.assertEqual(order["fsn_id"], "4100")
        self.assertEqual(order["shipping_name"], "Sample Recipient")
        self.assertEqual(order["items"][0]["name"], "Flowers")
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders WHERE fsn_id='4100'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (eid,)).fetchone()[0], 0)
        self.assertEqual([call[1] for call in self.calls].count(fsn_orders.ACCEPT), 1)

        self.fail_delivery = True
        with patch.object(self.main, "now_iso", return_value="2026-11-18T20:35:00+00:00"):
            self.pos.post(self.owner, f"/api/order/{eid}/status", {"status": "Taken/Delivered"})
        self.assertEqual(self.pos.get(self.owner, f"/api/order/{eid}")["fsn_delivery_status"], "Waiting for FSN confirmation")
        fsn_orders.tick(self.main)
        self.retry()
        fsn_orders.tick(self.main)
        confirms = [call for call in self.calls if call[1] == fsn_orders.DELIVER]
        self.assertEqual(confirms, [("production", fsn_orders.DELIVER,
                                     {"orderId": "4100", "send_email": "0", "deliveryDate": "20261118", "startTime": "1535"})])
        self.assertEqual(self.pos.get(self.owner, f"/api/order/{eid}")["fsn_delivery_status"], "Confirmed in FSN")

    def test_rejection_stays_in_history_and_card_details_are_never_persisted(self):
        order = incoming("4200", creditCard={"ccNumber": "fixture-sensitive", "vCode": "fixture-cvv"})
        self.queue["4200"] = order
        self.discover()
        self.assertNotIn("fixture-sensitive", json.dumps(self.inbox()))
        with closing(self.main.get_db()) as db:
            self.assertNotIn("fixture-cvv", db.execute("SELECT details FROM fsn_orders").fetchone()[0])
        self.decide("4200", status=409)
        self.decide("4200", action="reject", reason="Outside the delivery area")
        fsn_orders.tick(self.main)
        _, _, params = next(call for call in self.calls if call[1] == fsn_orders.REJECT)
        self.assertEqual(params["refuseReason"], "Outside the delivery area")
        self.assertTrue(params["refuseName"])
        with closing(self.main.get_rw()) as db, db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders WHERE fsn_id='4200'").fetchone()[0], 0)
            db.executemany("""INSERT INTO orders(entity_id,increment_id,channel_suffix,fsn_number,detail_status,
                order_type,delivery_date,source) VALUES (?,?,?,?, 'Received','Phone / Delivery','2026-11-18','archive')""", (
                (101, "500001-FSN-Web", "FSN-Web", "4200"),
                (102, "500002-FSN-Test", "FSN-Test", "4200"),
                (103, "500003-Wire Out", "Wire Out", "4200"),
            ))
        self.queue["4200"] = {**order, "contactMessage": "A later inbox snapshot"}
        self.discover()
        self.queue.clear()
        self.discover()
        self.queue["4200"] = order
        self.discover()
        self.assertEqual(self.inbox()["alerts"], [])
        self.assertEqual(self.inbox()["rows"], [])
        history = self.pos.get(self.owner, "/api/fsn/history?q=4200")["rows"]
        rejected = [row for row in history if row["state"] == "rejected"]
        self.assertEqual(len(rejected), 1)
        self.assertEqual((rejected[0]["entity_id"], rejected[0]["reason"], rejected[0]["rejected_by"]),
                         (None, params["refuseReason"], params["refuseName"]))
        self.assertNotIn(101, {row["entity_id"] for row in history})
        orders = self.pos.get(self.owner, "/api/orders?q=50000")
        self.assertEqual(orders["total"], 2)
        self.assertEqual({row["entity_id"] for row in orders["rows"]}, {102, 103})
        cashier, _, _ = self.pos.add_staff("fsn-rejection-cashier", [(1, "sales")])
        self.assertEqual(self.pos.get(cashier, "/api/search?q=500001-FSN-Web")["orders"], [])
        self.pos.get(self.owner, "/api/order/101", 404)
        self.assertNotIn(101, {row["entity_id"] for row in self.pos.get(self.owner, "/api/production")["rows"]})
        self.assertNotIn(101, {row["entity_id"] for row in self.pos.get(self.owner, "/api/deliveries?date=2026-11-18&all=1")["rows"]})

    def test_changed_offer_requires_review_and_mobile_delivery_uses_only_delivery_fields(self):
        self.queue["4250"] = incoming("4250")
        self.discover()
        self.decide("4250")
        self.queue["4250"]["orderValue"] = "120.00"
        fsn_orders.tick(self.main)
        self.assertFalse(any(operation == fsn_orders.ACCEPT for _, operation, _ in self.calls))
        self.assertEqual(self.inbox()["alerts"], [{"order_id": "4250", "revision": 2}])
        self.decide("4250")
        fsn_orders.tick(self.main)
        eid = self.inbox()["rows"][0]["entity_id"]
        _, driver_id, _ = self.pos.add_staff("wire-driver", [(1, "driver")])
        code_route = f"/api/admin/delivery-log/codes/{driver_id}"
        self.assertEqual(self.owner.put(code_route, json={"code": "WireDriver1"}).status_code, 200)
        phone = self.pos.client()
        root = "/delivery-log/api"
        self.pos.post(phone, root + "/session", {"code": "WireDriver1"})
        endpoint = f"{root}/stops/{eid}/delivered"
        delivery = {"date": "2026-11-18", "recipient": "Recipient name for local proof", "note": "Internal note",
                    "location_share_key": self.pos.share_driver_location(phone)}
        self.pos.post(phone, endpoint, delivery)
        self.assertTrue(self.pos.post(phone, endpoint, delivery)["already_delivered"])
        fsn_orders.tick(self.main)
        _, _, request = next(call for call in self.calls if call[1] == fsn_orders.DELIVER)
        self.assertEqual(set(request), {"orderId", "send_email", "deliveryDate", "startTime"})
        self.assertEqual(self.inbox()["rows"][0]["state"], "accepted")
        self.assertTrue(self.inbox()["rows"][0]["confirmed_at"])

    def test_settlements_are_idempotent_and_kept_out_of_customer_payments(self):
        self.queue["4300"] = incoming("4300")
        self.discover()
        self.decide("4300")
        fsn_orders.tick(self.main)
        base = "/api/accounting/wire-ledger"
        data = {"provider": "fsn", "environment": "production", "order_id": "4300",
                "amount": "35.00", "received_on": "2024-11-01", "reference": "FSN deposit 101", "request_key": "a" * 32}
        self.pos.post(self.owner, base + "/settlement", data)
        self.pos.post(self.owner, base + "/settlement", data)
        self.pos.post(self.owner, base + "/settlement", dict(data, amount="30.00"), 409)
        ledger = self.pos.get(self.owner, base)
        row, = ledger["rows"]
        self.assertEqual(ledger["balances"], [{"currency": "USD", "payout_cents": 8000, "received_cents": 3500,
                                               "remaining_known_cents": 4500, "unknown_payouts": 0}])
        self.assertEqual((row["fill_cents"], row["payout_cents"], row["received_cents"], row["remaining_cents"]),
                         (10000, 8000, 3500, 4500))
        self.assertEqual(row["payments"], [{"cents": 3500, "received_on": "2024-11-01", "reference": "FSN deposit 101"}])
        self.assertEqual(self.pos.get(self.owner, base + "?environment=development")["rows"], [])
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (row["entity_id"],)).fetchone()[0], 0)
        cashier, _, _ = self.pos.add_staff("fsn-cashier", [(1, "sales")])
        self.pos.get(cashier, base, 403)
        self.pos.post(cashier, base + "/settlement", data, 403)
        cancellation = {"environment": "production", "revision": 1, "confirmed": True}
        self.pos.post(cashier, "/api/fsn/inbox/4300/phone-cancel", cancellation, 403)
        self.pos.post(self.owner, "/api/fsn/inbox/4300/phone-cancel", cancellation, 409)
        self.assertEqual(self.pos.get(self.owner, base)["balances"], ledger["balances"])
        self.assertEqual(self.pos.get(cashier, "/api/fsn/inbox")["rows"][0]["state"], "accepted")

    def test_ticket_prints_saved_fsn_prices_delivery_tax_and_fill_value(self):
        self.queue["4500"] = incoming("4500", type="W", orderValue="115.75", deliveryCharge="10.75",
                                      taxes=[{"label": "State", "amount": "3.15"}, {"label": "Local", "amount": "2.10"}],
                                      discount={"amount": "4.25"},
                                      products=[{"name": "Flowers", "price": "85.00"}, {"name": "Vase", "price": "19.00"}])
        self.discover()
        self.decide("4500")
        fsn_orders.tick(self.main)
        eid = self.inbox()["rows"][0]["entity_id"]
        ticket = f"/print/{eid}/ticket?format=current"
        html = self.owner.get(ticket)
        self.assertEqual(html.status_code, 200)
        shop = html.text.split('class="panel store"', 1)[1].split("</section>", 1)[0]
        for text in ("FSN item price", "<td>$85.00</td>", "<td>$19.00</td>", "<b>Delivery</b> $10.75",
                     "<b>Tax</b> $5.25", "<b>FSN discount</b> $4.25", "<b>FSN fill value</b> $115.75"):
            self.assertIn(text, shop)
        self.assertNotIn("$80.00", html.text)
        order = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual(order["financial"]["kind"], financials.WIRE_ORDER)
        self.assertEqual(order["financial"]["invoice_total"], 115.75)
        self.assertEqual(order["payments"], [])
        for panel in ("address", "acknowledgment", "enclosure", "driver"):
            section = html.text.split(f'class="panel {panel}"', 1)[1].split("</section>", 1)[0]
            self.assertNotIn("$85.00", section)
            self.assertNotIn("$115.75", section)

        from uuid import uuid4
        endpoint = "/api/terminal-print"
        terminal = self.pos.post(self.owner, "/api/settings/terminal-printers", {"name": "FSN counter"})["terminal_id"]
        pairing = self.pos.post(self.owner, endpoint + f"/setup/{terminal}", {"action": "pair"})
        device = self.pos.client()
        token = self.pos.post(device, endpoint + "/device/pair", {"code": pairing["code"]})["token"]
        headers = {"Authorization": "Bearer " + token}
        self.assertEqual(self.owner.put("/api/settings/terminal-printers/" + terminal,
                                       json={"mode": "configured", "printers": {"ticket": "Office"}}).status_code, 200)
        inventory = {"printers": ["Office"]}
        self.assertEqual(device.post(endpoint + "/device/poll", headers=headers, json=inventory).status_code, 200)
        self.pos.post(self.owner, endpoint + "/jobs", {"key": str(uuid4()), "path": ticket})
        printed = device.post(endpoint + "/device/poll", headers=headers, json=inventory).json()["job"]["html"]
        for text in ("<td>$85.00</td>", "<b>Delivery</b> $10.75", "<b>Tax</b> $5.25"):
            self.assertIn(text, printed)

        designer, _, _ = self.pos.add_staff("fsn-ticket-designer", [(self.pos.branch, "designer")])
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET fulfillment_location_id=? WHERE entity_id=?", (self.pos.branch, eid))
        redacted = designer.get(ticket)
        self.assertEqual(redacted.status_code, 200)
        self.assertIn("Flowers", redacted.text)
        for amount in ("$85.00", "$10.75", "$5.25", "$115.75"):
            self.assertNotIn(amount, redacted.text)

    def test_fsn_ticket_distinguishes_zero_from_unavailable_amounts(self):
        scenarios = (
            ("4501", None, [{"label": "Tax", "amount": "0.00"}], "Not supplied by FSN", "CAD 0.00"),
            ("4502", "0.00", [{"label": "State", "amount": "3.15"}, {"label": "Local"}], "CAD 0.00", "Not supplied by FSN"),
        )
        for key, delivery, taxes, expected_delivery, expected_tax in scenarios:
            with self.subTest(order_id=key):
                self.queue[key] = incoming(key, currency="CAD", deliveryCharge=delivery, taxes=taxes,
                                           products=[{"name": "Flowers"}])
                self.discover()
                self.decide(key)
                fsn_orders.tick(self.main)
                eid = next(row["entity_id"] for row in self.inbox()["rows"] if row["order_id"] == key)
                ticket = self.owner.get(f"/print/{eid}/ticket?format=current")
                self.assertEqual(ticket.status_code, 200)
                self.assertIn(f"<b>Delivery</b> {expected_delivery}", ticket.text)
                self.assertIn(f"<b>Tax</b> {expected_tax}", ticket.text)
                self.assertIn("<td>Not supplied by FSN</td>", ticket.text)
                self.assertIn("<b>FSN fill value</b> CAD 100.00", ticket.text)

    def test_received_fsn_totals_show_in_orders_search_details_and_invoice_without_customer_debt(self):
        self.queue["4600"] = incoming("4600", orderValue="115.75", payOut="80.00", deliveryCharge="10.75",
                                      taxes=[{"label": "Sales tax", "amount": "5.25"}],
                                      discount={"amount": "4.25"}, products=[{"name": "Flowers", "price": "104.00"}])
        self.discover()
        self.decide("4600")
        fsn_orders.tick(self.main)
        eid = self.inbox()["rows"][0]["entity_id"]
        row = next(row for row in self.pos.get(self.owner, "/api/orders")["rows"] if row["entity_id"] == eid)
        self.assertEqual(row["grand_total"], 115.75)
        search = self.pos.get(self.owner, "/api/search?q=Sample%20Recipient")
        self.assertEqual(next(row for row in search["orders"] if row["entity_id"] == eid)["grand_total"], 115.75)
        deliveries = self.pos.get(self.owner, "/api/deliveries?date=2026-11-18&all=1&scope=sales")
        self.assertEqual(next(row for row in deliveries["rows"] if row["entity_id"] == eid)["grand_total"], 115.75)
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual((detail["subtotal"], detail["delivery_charge"], detail["tax"], detail["pos_discount"]), (104, 10.75, 5.25, -4.25))
        self.assertEqual(detail["financial"]["invoice_total"], 115.75)
        self.assertEqual(detail["financial"]["kind"], financials.WIRE_ORDER)
        self.assertIsNone(detail["financial"]["due"])
        self.assertEqual(detail["payments"], [])
        self.assertEqual((detail["items"][0]["price"], detail["items"][0]["row_total"]), (104, 104))
        invoice = self.owner.get(f"/print/{eid}/invoice?format=current")
        self.assertEqual(invoice.status_code, 200)
        self.assertIn("$115.75", invoice.text)
        self.assertIn("$5.25", invoice.text)
        self.assertIn("Payment handled by Flower Shop Network", invoice.text)
        self.assertNotIn("Amount due", invoice.text)
        with closing(self.main.get_db()) as db:
            totals = financials.summarize(financials.OrderLedger(db, entity_id=eid).entries.values())
            self.assertEqual((totals["invoices"], totals["billed"], totals["payments"]), (0, 0, 0))

    def test_startup_repairs_existing_fsn_amounts_once_without_replacing_known_values_or_posting_payments(self):
        self.queue["4700"] = incoming("4700")
        self.discover()
        self.decide("4700")
        fsn_orders.tick(self.main)
        eid = self.inbox()["rows"][0]["entity_id"]
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET grand_total=NULL,base_grand_total=NULL,subtotal=NULL,tax=NULL,delivery_charge=12 WHERE entity_id=?", (eid,))
            db.execute("UPDATE order_items SET price=NULL,subtotal=NULL,row_total=NULL WHERE entity_id=?", (eid,))
            fsn_orders.migrate(db)
            row = db.execute("SELECT grand_total,tax,delivery_charge FROM orders WHERE entity_id=?", (eid,)).fetchone()
            self.assertEqual(tuple(row), (100, 5, 12))
            self.assertEqual(db.execute("SELECT price FROM order_items WHERE entity_id=?", (eid,)).fetchone()[0], 90)
            audit_before = db.execute("SELECT count(*) FROM audit_log WHERE field='fsn_amounts_restored'").fetchone()[0]
            fsn_orders.migrate(db)
            self.assertEqual(db.execute("SELECT count(*) FROM audit_log WHERE field='fsn_amounts_restored'").fetchone()[0], audit_before)
            self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (eid,)).fetchone()[0], 0)
        self.assertEqual(self.pos.get(self.owner, f"/api/order/{eid}")["financial"]["invoice_total"], 100)

    def test_missing_fsn_order_value_stays_unknown_instead_of_using_payout_or_guessed_components(self):
        self.queue["4800"] = incoming("4800", orderValue=None, taxes=[{"label": "Unknown", "amount": None}],
                                      products=[{"name": "Flowers", "price": None}])
        self.discover()
        self.decide("4800")
        fsn_orders.tick(self.main)
        eid = self.inbox()["rows"][0]["entity_id"]
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertIsNone(detail["grand_total"])
        self.assertIsNone(detail["subtotal"])
        self.assertIsNone(detail["tax"])
        self.assertIsNone(detail["financial"]["invoice_total"])
        self.assertEqual(detail["delivery_charge"], 10)
        self.assertIsNone(detail["items"][0]["price"])
        self.assertEqual(self.pos.get(self.owner, "/api/accounting/wire-ledger")["rows"][0]["payout_cents"], 8000)
