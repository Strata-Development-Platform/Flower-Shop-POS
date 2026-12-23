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

    def checkout(self, routing="auto", **charges):
        draft = {"provider": "fsn", "routing": routing, "address": self.address, "phone": "803-555-0100"}
        if routing == "florist":
            draft.update(florist_id="221", florist_name="Rose Shop")
        body = {"payment_method": "cash", "order_type": "Phone / Wire Out", "channel_suffix": "Wire Out", "recipient_name": "Test Recipient",
                "shipping_address": "10 Main Street\nColumbia, SC 29201", "delivery_date": self.delivery,
                "card_message": "Happy birthday!\nFrom the team", "delivery_charge": 0, "wire_out_fee": "12.00",
                "items": [{"name": "Roses", "qty": "2", "price": "28.00", "discount": "6.00"}],
                "request_key": "wire-out-checkout-key", "wire_out": draft}
        body.update(charges)
        result = self.pos.post(self.owner, "/api/orders", body)
        self.assertEqual(self.pos.post(self.owner, "/api/orders", body), result)
        return result

    def action(self, eid, path, body=None, status=200):
        return self.pos.post(self.owner, f"/api/order/{eid}/wire-out" + path, body or {}, status)

    def pay(self, eid):
        self.pos.post(self.owner, "/api/staff/register", {"register_id": 1})
        url = f"/api/order/{eid}/payment-type"
        preview = self.pos.get(self.owner, url)
        return self.pos.post(self.owner, url, {"method": "cash", "mark_paid": True,
            "digest": preview["digest"], "reason": "Customer paid before Wire-Out dispatch"})

    def fsn_order(self, status="Processing", amount="54.34"):
        return {"id": "4200", "status": status, "charge": "43.75", "currency": "USD",
                "orderValue": amount, "dateDelivery": self.delivery,
                "recipient": {"firstName": "Test", "lastName": "Recipient", "address": "10 Main Street", "zip": "29201"},
                **({"dateCompleted": self.delivery} if status == "Complete" else {})}

    def test_mismatched_checkout_shows_both_addresses_and_fields_without_saving_or_sending(self):
        body={"payment_method":"cash","order_type":"Phone / Wire Out","channel_suffix":"Wire Out",
              "recipient_name":"Test Recipient","shipping_address":"20 Other Road\nCharleston, SC 29401",
              "delivery_date":self.delivery,"items":[{"name":"Flowers","price":"20"}],"delivery_charge":0,
              "wire_out":{"provider":"fsn","routing":"auto","address":self.address,"phone":"8035550100"}}
        with closing(self.main.get_db()) as db:
            before={table:db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in ('orders','payments','wire_out_orders')}
        with patch.object(fsn,'call_fsn') as vendor:
            error=self.pos.post(self.owner,'/api/orders',body,400)
            vendor.assert_not_called()
        self.assertEqual(error['code'],'wire_out_address_mismatch')
        comparison=error['address_comparison']
        self.assertEqual(comparison['order_address'],body['shipping_address'])
        self.assertEqual(comparison['wire_address'],'10 Main Street\nColumbia, SC 29201')
        self.assertEqual({field['key'] for field in comparison['fields']},{'street','city','postal'})
        self.assertIn('Street address',error['error'])
        with closing(self.main.get_db()) as db:
            self.assertEqual({table:db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in before},before)

    def test_saved_routing_review_and_send_use_the_same_address_comparison(self):
        eid=self.checkout()['entity_id']
        with closing(self.main.get_rw()) as db,db:
            db.execute('UPDATE orders SET shipping_addr_raw=? WHERE entity_id=?',('20 Other Road\nColumbia, SC 29201',eid))
        options={'provider':'fsn','routing':'auto','address':self.address,'phone':'8035550100'}
        with patch.object(fsn,'call_fsn') as vendor:
            for path,body in [('',options),('/review',{}),('/send',{'digest':'a'*64})]:
                error=self.action(eid,path,body,409)
                self.assertEqual(error['code'],'wire_out_address_mismatch')
                self.assertEqual(error['address_comparison']['fields'],[{'key':'street','label':'Street address'}])
            vendor.assert_not_called()
        corrected={**options,'address':{**self.address,'street':'20 Other Road'}}
        self.action(eid,'',corrected)
        self.assertIn('20 Other Road',self.action(eid,'/review')['address'])

    def test_address_formatting_still_matches_but_meaningful_differences_are_blocked(self):
        parts={**self.address,'company':'Example Venue','unit':'Suite 4','country':'US'}
        draft={'provider':'fsn','routing':'auto','address':parts,'phone':'8035550100'}
        address='example venue, 10 MAIN STREET, suite 4, columbia sc 29201, us'
        self.assertEqual(wire_out.options(self.main.get_db,draft,address)['provider'],'fsn')
        for changed in ({'street':'10 Main St'},{'unit':'Suite 5'},{'postal':'29202'},{'country':'CA'}):
            with self.subTest(changed=changed),self.assertRaises(wire_out.AddressMismatch):
                wire_out.options(self.main.get_db,{**draft,'address':{**parts,**changed}},address)
        with self.assertRaisesRegex(ValueError,'City, ZIP or postal code'):
            wire_out.normalize_address({**parts,'city':'','postal':''})

    def test_missing_florist_defaults_to_automatic_routing(self):
        base = {'provider': 'fsn', 'address': self.address, 'phone': '8035550100'}
        shipping = '10 Main Street\nColumbia, SC 29201'
        for route in ({}, {'routing': ''}, {'routing': 'florist'}, {'routing': 'florist', 'florist_id': ''}):
            with self.subTest(route=route):
                result = wire_out.options(self.main.get_db, {**base, **route}, shipping)
                self.assertEqual((result['routing'], result['florist_id']), ('auto', None))
        selected = wire_out.options(self.main.get_db, {**base, 'routing': 'florist', 'florist_id': '221'}, shipping)
        self.assertEqual((selected['routing'], selected['florist_id']), ('florist', '221'))
        with self.assertRaises(ValueError):
            wire_out.options(self.main.get_db, {**base, 'routing': 'florist', 'florist_id': 'invalid'}, shipping)

    def test_external_cancellation_verification_preserves_provider_status_and_allows_removal(self):
        eid = self.checkout()['entity_id']
        self.pay(eid)
        review = self.action(eid, '/review')
        with patch.object(fsn, 'call_fsn', return_value={'id': '4200', 'order': self.fsn_order()}):
            self.action(eid, '/send', {'digest': review['digest']})
        url = f'/api/order/{eid}/removal/preview'
        before = self.pos.post(self.owner, url, {})
        self.assertTrue(any(b.get('action') == 'wire_out' for b in before['blockers']))
        evidence = {'remote_id': '4200', 'environment': 'development', 'reference': 'FSN support case 123',
                    'reason': 'Support confirmed cancellation and reviewed charges', 'confirmed': True}
        self.action(eid, '/verify-cancellation', {**evidence, 'confirmed': False}, 400)
        self.action(eid, '/verify-cancellation', {**evidence, 'remote_id': '9999'}, 409)
        self.action(eid, '/verify-cancellation', evidence)
        self.assertTrue(self.action(eid, '/verify-cancellation', evidence)['already_verified'])
        after = self.pos.post(self.owner, url, {})
        self.assertFalse(any(b.get('action') == 'wire_out' for b in after['blockers']))
        self.assertEqual(after['refund_cents'], before['refund_cents'])
        row = self.pos.get(self.owner, f'/api/order/{eid}')['wire_out']
        self.assertTrue(row['cancellation_verified'])
        self.assertEqual(row['remote_status'], 'Processing')
        self.assertEqual(row['charge_cents'], 4375)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM audit_log WHERE tbl='orders' AND row_id=? AND field='fsn_cancellation_verified'", (str(eid),)).fetchone()[0], 1)
        with patch.object(fsn, 'call_fsn', return_value={'order': self.fsn_order('Complete')}):
            self.action(eid, '/refresh')
        self.assertTrue(any(b.get('action') == 'wire_out' for b in self.pos.post(self.owner, url, {})['blockers']))
        self.action(eid, '/verify-cancellation', evidence, 409)

    def test_automatic_route_sends_once_and_tracks_provider_charge(self):
        with patch.object(fsn, "call_fsn") as vendor:
            order = self.checkout()
            eid = order["entity_id"]
            self.pay(eid)
            self.assertNotIn(eid, [row["entity_id"] for row in self.pos.get(self.owner, "/api/production")["rows"]])
            draft = self.pos.get(self.owner, f"/api/order/{eid}")["wire_out"]
            self.assertEqual(draft["state"], "ready")
            review = self.action(eid, "/review")
            self.assertEqual((review["fill_cents"], review["wire_fee_cents"]), (5434, 1200))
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
        self.pay(eid)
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

    def test_selected_florist_after_first_hundred_is_eligible_at_send(self):
        eid = self.checkout("florist", delivery_charge="15.00", wire_out_fee="9.00", tips="2.00")["entity_id"]
        self.pay(eid)
        review = self.action(eid, "/review")
        results = [{"id": str(index), "name": "Alternative"} for index in range(1000, 1150)] + [{"id": "221"}]
        with patch.object(fsn, "call_fsn", side_effect=[{"searchResult": results}, {"id": "4200", "order": self.fsn_order(amount="69.13")}]) as vendor:
            self.action(eid, "/send", {"digest": review["digest"]})
        self.assertEqual(vendor.call_args_list[0].args[2]["orderAmount"], "69.13")
        self.assertEqual(vendor.call_args_list[1].args[2]["receivingFloristId"], "221")

    def test_wire_out_requires_real_phone_even_when_local_placeholders_are_allowed(self):
        for phone in ("", "x", "803555"):
            body = {"provider": "fsn", "routing": "auto", "address": self.address, "phone": phone}
            with self.subTest(phone=phone), self.assertRaisesRegex(ValueError, "10-digit"):
                wire_out.options(self.main.get_db, body, "10 Main Street\nColumbia, SC 29201")

    def test_changed_address_invalidates_review_and_live_send_requires_enablement(self):
        self.settings(fsn_environment="production", fsn_live_wire_out=True)
        eid = self.checkout()["entity_id"]
        self.pay(eid)
        self.settings(fsn_live_wire_out=False)
        review = self.action(eid, "/review")
        with patch.object(fsn, "call_fsn") as vendor:
            error = self.action(eid, "/send", {"digest": review["digest"]}, 409)
            self.assertIn("enable live Wire-Out", error["error"])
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

    def test_wire_out_sends_product_plus_delivery_plus_tax_and_keeps_service_fee_separate(self):
        order = self.checkout(delivery_charge="15.00", wire_out_fee="9.00", tips="2.00")
        eid = order["entity_id"]
        self.pay(eid)
        details = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual((details["delivery_charge"], details["wire_out_fee"], details["tax"], details["grand_total"]),
                         (15, 9, 4.13, 80.13))
        preview = self.action(eid, "/review")
        self.assertEqual((preview["merchandise_cents"], preview["delivery_cents"], preview["tax_cents"],
                          preview["fill_cents"], preview["wire_fee_cents"]), (5000, 1500, 413, 6913, 900))
        with patch.object(fsn, "call_fsn", return_value={"id": "4200", "order": self.fsn_order(amount="69.13")}) as vendor:
            self.action(eid, "/send", {"digest": preview["digest"]})
        payload = vendor.call_args.args[2]
        self.assertEqual(payload["totalOrderValue"], "69.13")
        self.assertEqual(payload["products[0][price]"], payload["totalOrderValue"])
        self.assertIn("Delivery 15.00; Tax 4.13", payload["products[0][description]"])
        self.assertFalse(any(key.startswith("taxes[") for key in payload))
        self.assertEqual(self.pos.get(self.owner, f"/api/order/{eid}")["wire_out"]["fill_cents"], 6913)

    def test_combined_value_preserves_multiple_items_and_discounts_and_rejects_unknown_tax(self):
        eid = self.checkout(delivery_charge="15.00", wire_out_fee="9.00", discount_total="5.00", items=[
            {"name": "Roses", "qty": 1, "price": "50.00"}, {"name": "Vase", "qty": 1, "price": "10.00"}])["entity_id"]
        review = self.action(eid, "/review")
        self.assertEqual((review["merchandise_cents"], review["tax_cents"], review["fill_cents"]), (5500, 483, 7483))
        with closing(self.main.get_db()) as db:
            _, payload = wire_out.prepare(db, wire_out.row_for(db, eid))
        self.assertEqual(payload["products[0][price]"], "74.83")
        self.assertNotIn("products[1][price]", payload)
        self.assertIn("Roses", payload["products[0][description]"])
        self.assertIn("Vase", payload["products[0][description]"])
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET tax=NULL WHERE entity_id=?", (eid,))
        self.action(eid, "/review", status=409)

    def test_wire_service_fee_default_and_overrides(self):
        def fee(path):
            return next(row for row in self.pos.get(self.owner, path) if row["key"] == "wire_service_fee")

        self.assertEqual(fee("/api/settings")["value"], "0.00")
        with closing(self.main.get_rw()) as db, db:
            db.execute("INSERT INTO settings(key,value,label) VALUES(?,?,?)",
                       (self.main.IMPORTED_WIRE_FEE, "$6.50", "Imported wire fee"))
        self.assertEqual(fee("/api/settings")["value"], "6.50")
        self.assertEqual(fee("/api/settings?view=location")["value"], "6.50")
        self.settings(wire_service_fee="0")
        self.assertEqual(fee("/api/settings?view=location")["value"], "0.00")
        self.settings(wire_service_fee="8.5", tax_rate="0", storefront_wire_service_fee="13.00")
        self.assertEqual(fee("/api/settings")["value"], "8.50")
        for bad in ("-1", "NaN", "1.005", "invalid", "1e80"):
            self.pos.post(self.owner, "/api/settings", {"wire_service_fee": bad}, 400)
        self.pos.post(self.owner, "/api/location/settings", {"wire_service_fee": "-1"}, 400)
        self.pos.post(self.owner, "/api/location/settings", {"wire_service_fee": "7.25"})
        self.assertEqual(fee("/api/settings?view=location")["value"], "7.25")

        def quote(suffix, **changes):
            data = {"items": [{"name": "Flowers", "price": "20"}], "payment_method": "cash",
                    "delivery_charge": "0", "channel_suffix": suffix, **changes}
            return self.pos.post(self.owner, "/api/orders/quote", data)["grand_total"]

        self.assertEqual(quote("Wire Out"), 27.25)
        self.pos.post(self.owner, "/api/location/settings", {"_inherit": ["wire_service_fee"]})
        self.assertEqual(quote("Wire Out-HA"), 28.50)
        self.assertEqual(quote("Wire Out", wire_out_fee="0"), 20)
        self.assertEqual(quote("Wire Out", wire_out_fee="2.75"), 22.75)
        for suffix in ("", "PU", "FSN-Web", "Web-Wire Out"):
            self.assertEqual(quote(suffix), 20)
        self.assertEqual(quote("Web-Wire Out", wire_out_fee="13"), 33)
        order = self.checkout(wire_out_fee="3.50")
        self.settings(wire_service_fee="11")
        saved = self.pos.get(self.owner, f"/api/order/{order['entity_id']}")
        self.assertEqual(saved["wire_out_fee"], 3.5)

    def test_wire_out_charge_validation_and_zero_delivery_and_tax(self):
        body = {"payment_method": "cash", "order_type": "Phone / Wire Out", "channel_suffix": "Wire Out",
                "items": [{"name": "Flowers", "price": 20}]}
        for fields in ({"delivery_charge": "-1"}, {"wire_out_fee": "-1"}, {"wire_out_fee": "NaN"}):
            self.pos.post(self.owner, "/api/orders/quote", {**body, **fields}, 400)
        self.settings(tax_rate="0")
        eid = self.checkout(delivery_charge="0", wire_out_fee="0")["entity_id"]
        review = self.action(eid, "/review")
        self.assertEqual((review["delivery_cents"], review["tax_cents"], review["fill_cents"]), (0, 0, 5000))
