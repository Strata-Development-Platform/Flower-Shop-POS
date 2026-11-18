"""Wire-Out dispatch, verifiable retries, and provider accounting."""
from contextlib import closing
from datetime import datetime, timedelta
import os
import unittest
from unittest.mock import patch

import test_locations
from app import financials, fsn, fsn_orders, fsn_workspace, wire_out


class WireOutTest(unittest.TestCase):
    def setUp(self):
        self.pos = test_locations.LocationTest("runTest")
        self.pos.setUp()
        self.addCleanup(self.pos.doCleanups)
        self.main, self.owner = self.pos.main, self.pos.owner
        self.enterContext(patch.dict(os.environ, {"POS_FSN_DEVELOPMENT_API_TOKEN": "test-development",
                                                  "POS_FSN_PRODUCTION_API_TOKEN": "test-production"}))
        self.settings(fsn_enabled=True, fsn_environment="development")
        self.delivery = (datetime.now(financials.SHOP_TIME).date() + timedelta(days=1)).isoformat()
        self.address = {"street": "10 Main Street", "city": "Columbia", "state": "SC", "postal": "29201"}

    def settings(self, **values):
        return self.pos.post(self.owner, "/api/settings", values)

    def checkout(self, routing="auto"):
        draft = {"provider": "fsn", "routing": routing, "address": self.address, "phone": "803-555-0100"}
        if routing == "florist":
            draft.update(florist_id="221", florist_name="Rose Shop")
        body = {"order_type": "Phone / Wire Out", "channel_suffix": "Wire Out", "recipient_name": "Test Recipient",
                "shipping_address": "10 Main Street\nColumbia, SC 29201", "delivery_date": self.delivery,
                "card_message": "Happy birthday!\nFrom the team", "delivery_charge": 0, "wire_out_fee": "12.00",
                "items": [{"name": "Roses", "qty": "2", "price": "28.00", "discount": "6.00"}],
                "request_key": "wire-out-checkout-key", "wire_out": draft}
        result = self.pos.post(self.owner, "/api/orders", body)
        self.assertEqual(self.pos.post(self.owner, "/api/orders", body), result)
        return result

    def action(self, eid, path, body=None, status=200):
        return self.pos.post(self.owner, f"/api/order/{eid}/wire-out" + path, body or {}, status)

    def fsn_order(self, status="Processing"):
        return {"id": "4200", "status": status, "charge": "43.75", "currency": "USD",
                "orderValue": "50.00", "dateDelivery": self.delivery,
                "recipient": {"firstName": "Test", "lastName": "Recipient", "address": "10 Main Street", "zip": "29201"},
                **({"dateCompleted": self.delivery} if status == "Complete" else {})}

    def test_automatic_route_sends_once_and_tracks_provider_charge(self):
        with patch.object(fsn, "call_fsn") as vendor:
            order = self.checkout()
            eid = order["entity_id"]
            self.assertNotIn(eid, [row["entity_id"] for row in self.pos.get(self.owner, "/api/production")["rows"]])
            draft = self.pos.get(self.owner, f"/api/order/{eid}")["wire_out"]
            self.assertEqual(draft["state"], "ready")
            review = self.action(eid, "/review")
            self.assertEqual((review["fill_cents"], review["wire_fee_cents"]), (5000, 1200))
            self.assertEqual(review["customer_cents"], round(order["grand_total"] * 100))
            vendor.assert_not_called()
            vendor.return_value = {"id": "4200", "order": self.fsn_order()}
            payload = {"digest": review["digest"]}
            self.assertEqual(self.action(eid, "/send", payload)["remote_id"], "4200")
            self.assertEqual(self.action(eid, "/send", payload)["remote_id"], "4200")
            vendor.assert_called_once()
            env, method, fields = vendor.call_args.args
            self.assertEqual((env, method), ("development", wire_out.SEND))
            self.assertNotIn("receivingFloristId", fields)
            self.assertEqual(fields["products[0][price]"], fields["totalOrderValue"])
            self.assertEqual(fields["cardMessage"], "Happy birthday!\nFrom the team")
            vendor.return_value = {"order": self.fsn_order("Complete")}
            self.action(eid, "/refresh")
        wire = self.pos.get(self.owner, f"/api/order/{eid}")["wire_out"]
        self.assertEqual((wire["remote_status"], wire["completed_on"]), ("Complete", self.delivery))
        archived = self.pos.get(self.owner, "/api/fsn/history?q=4200")["rows"]
        self.assertEqual([(row["order_id"], row["source"]) for row in archived], [("4200", "outbound")])
        ledger = self.pos.get(self.owner, "/api/accounting/wire-ledger?environment=development")
        self.assertEqual([(row["remote_id"], row["charge_cents"]) for row in ledger["outbound"]], [("4200", 4375)])
        self.assertEqual(self.pos.get(self.owner, "/api/accounting/wire-ledger")["outbound"], [])

    def test_selected_florist_is_rechecked_and_lost_response_requires_verification(self):
        eid = self.checkout("florist")["entity_id"]
        review = self.action(eid, "/review")
        with patch.object(fsn, "call_fsn", return_value={"searchResult": [{"id": "221", "blocked": True}]}) as vendor:
            self.action(eid, "/send", {"digest": review["digest"]}, 409)
            self.assertEqual(vendor.call_args.args[1], fsn_workspace.FIND_FLORISTS)
        with patch.object(fsn, "call_fsn", side_effect=[{"searchResult": [{"id": "221"}]},
                                                       fsn.ResponseError("lost response")]) as vendor:
            self.action(eid, "/send", {"digest": review["digest"]}, 409)
            self.assertEqual(vendor.call_args.args[2]["receivingFloristId"], "221")
            self.action(eid, "/send", {"digest": review["digest"]}, 409)
            self.assertEqual(vendor.call_count, 2)
        self.assertEqual(self.pos.get(self.owner, f"/api/order/{eid}")["wire_out"]["state"], "uncertain")
        with patch.object(fsn, "call_fsn", return_value={"order": {**self.fsn_order(), "orderValue": "51.00"}}):
            self.action(eid, "/verify", {"remote_id": "4200"}, 409)
        with patch.object(fsn, "call_fsn", return_value={"order": self.fsn_order()}) as vendor:
            self.assertEqual(self.action(eid, "/verify", {"remote_id": "4200"})["remote_id"], "4200")
            self.assertEqual(vendor.call_args.args[1], fsn_orders.GET_ORDER)

    def test_changed_address_invalidates_review_and_live_send_requires_enablement(self):
        self.settings(fsn_environment="production")
        eid = self.checkout()["entity_id"]
        review = self.action(eid, "/review")
        with patch.object(fsn, "call_fsn") as vendor:
            self.action(eid, "/send", {"digest": review["digest"]}, 409)
            self.settings(fsn_live_wire_out=True)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE orders SET shipping_addr_raw='20 Main Street, Columbia, SC 29201' WHERE entity_id=?", (eid,))
            self.action(eid, "/send", {"digest": review["digest"]}, 409)
            vendor.assert_not_called()
        self.action(eid, "", {"provider": "fsn", "routing": "auto", "phone": "8035550100",
                              "address": {**self.address, "street": "20 Main Street"}})
        self.assertNotEqual(self.action(eid, "/review")["digest"], review["digest"])

    def test_service_limit_uses_unrounded_one_way_miles_without_distance_pricing(self):
        self.settings(delivery_distance_enabled=False, delivery_cutoff_miles="125")
        with patch.object(self.main, "google_api_key", return_value="route-fixture"), patch.object(
                self.main.delivery_routing, "driving_distances", side_effect=[(201168, 234000), (201169, 234000)]):
            calculate = lambda: self.pos.post(self.owner, "/api/delivery/quote", {"address": "10 Main St, Columbia, SC 29201"})
            self.assertFalse(calculate()["out_of_area"])
            out = calculate()
            self.assertTrue(out["out_of_area"])
            self.assertEqual(out["cutoff_miles"], 125)
            self.assertFalse(out["requires_override"])

    def test_alert_volume_keeps_standard_and_defaults_loud(self):
        self.assertEqual(self.pos.get(self.owner, "/api/fsn/inbox?alerts=1")["alert_volume"], "loud")
        self.pos.post(self.owner, "/api/settings", {"fsn_alert_volume": "extreme"}, 400)
        self.settings(fsn_alert_sound="bell", fsn_alert_volume="standard")
        alert = self.pos.get(self.owner, "/api/fsn/inbox?alerts=1")
        self.assertEqual((alert["alert_sound"], alert["alert_volume"]), ("bell", "standard"))
