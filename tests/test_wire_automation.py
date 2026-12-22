"""Paid Wire-Out dispatch, hourly provider status and scoped delivery notices."""
from contextlib import closing
import json
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from app import fsn, wire_out, phone_notifications
import test_wire_out


class WireAutomationTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_wire_out.WireOutTest("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.pos, self.main, self.owner = self.fixture.pos, self.fixture.main, self.fixture.owner
        self.pos.post(self.owner, "/api/staff/register", {"register_id": 1})
        self.client = fsn.Client.from_environment(self.main.get_db)
        self.number = 0

    def checkout(self, **values):
        self.number += 1
        return self.fixture.checkout(request_key=f"wire-automation-checkout-{self.number}", **values)

    def row(self, eid):
        with closing(self.main.get_db()) as db:
            return dict(wire_out.row_for(db, eid))

    def paid(self):
        return self.checkout(payment={"method": "cash", "amount": "66.34"})

    def send(self, eid):
        with patch.object(fsn, "call_fsn", return_value={"id": "4200", "order": self.fixture.fsn_order()}) as vendor:
            wire_out.dispatch_paid(self.main, self.client)
        self.assertEqual(vendor.call_count, 1)
        self.assertEqual(vendor.call_args.args[1], wire_out.SEND)
        self.assertEqual(self.row(eid)["state"], "sent")

    def test_full_payment_automatically_sends_once_without_review_even_after_restart(self):
        with patch.object(fsn, "call_fsn") as vendor:
            order = self.paid()
            self.assertTrue(order["wire_out_queued"])
            vendor.assert_not_called()  # payment is committed before the provider call
        eid = order["entity_id"]
        with closing(self.main.get_rw()) as db, db:
            wire_out.migrate(db)
        self.send(eid)
        with patch.object(fsn, "call_fsn") as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()
        self.assertEqual(self.row(eid)["remote_id"], "4200")

    def test_cash_credit_and_check_dispatch_once_after_payment_with_either_routing_choice(self):
        for method in ("cash", "credit_card", "check"):
            for routing in ("auto", "florist"):
                with self.subTest(method=method, routing=routing):
                    result = self.checkout(routing=routing, payment_method=method,
                        payment={"method": method, "amount": "66.34"},
                        **({"check_number": "001234"} if method == "check" else {}))
                    eid = result["entity_id"]
                    self.assertTrue(result["wire_out_queued"])
                    detail = self.pos.get(self.owner, f"/api/order/{eid}")
                    self.assertFalse(detail["wire_out"]["house_account"])
                    self.assertTrue(detail["wire_out"]["fully_paid"])
                    remote_id = str(4200 + self.number)
                    response = {"id": remote_id, "order": {**self.fixture.fsn_order(), "id": remote_id}}
                    responses = ([{"searchResult": [{"id": "221"}]}, response]
                                 if routing == "florist" else [response])
                    with patch.object(fsn, "call_fsn", side_effect=responses) as vendor:
                        wire_out.dispatch_paid(self.main, self.client)
                        wire_out.dispatch_paid(self.main, self.client)
                    sends = [call for call in vendor.call_args_list if call.args[1] == wire_out.SEND]
                    self.assertEqual(len(sends), 1)
                    self.assertEqual(sends[0].args[2].get("receivingFloristId"), "221" if routing == "florist" else None)
                    self.assertEqual(self.row(eid)["state"], "sent")
                    self.assertEqual(detail["financial"]["due"], 0)

    def test_unpaid_and_partial_orders_cannot_bypass_payment_through_manual_send(self):
        for method in ("cash", "credit_card", "check"):
            for amount in (None, "10"):
                with self.subTest(method=method, amount=amount):
                    fields = {"payment_method": method}
                    if amount:
                        fields["payment"] = {"method": method, "amount": amount}
                    if method == "credit_card" and amount is None:
                        # Checkout now rejects blank card amounts. Recreate an older
                        # unpaid credit ticket so the manual-send guard still gets tested.
                        eid = self.checkout()["entity_id"]
                        with closing(self.main.get_rw()) as db, db:
                            db.execute("""UPDATE orders SET payment_method='credit_card',
                                payment_method_print='Credit' WHERE entity_id=?""", (eid,))
                    else:
                        eid = self.checkout(**fields)["entity_id"]
                    preview = self.fixture.action(eid, "/review")
                    with patch.object(fsn, "call_fsn") as vendor:
                        error = self.fixture.action(eid, "/send", {"digest": preview["digest"]}, 409)
                        self.assertIn("Record the full payment", error["error"])
                        wire_out.dispatch_paid(self.main, self.client)
                        vendor.assert_not_called()
                    self.assertEqual(self.row(eid)["state"], "ready")

    def test_unpaid_and_partial_orders_wait_until_actual_full_payment(self):
        unpaid = self.checkout()["entity_id"]
        partial = self.checkout(payment={"method": "cash", "amount": "10"})["entity_id"]
        with patch.object(fsn, "call_fsn") as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()
        view = self.pos.get(self.owner, f"/api/order/{partial}/payment-type")
        self.pos.post(self.owner, f"/api/order/{partial}/payment-type", {
            "digest": view["digest"], "reason": "Received balance", "method": "cash", "mark_paid": True})
        self.send(partial)
        self.assertEqual(self.row(unpaid)["state"], "ready")

    def test_confirmed_house_account_charge_dispatches_before_collection_without_claiming_paid(self):
        order = self.checkout(payment_method="house_account", charge_to_house_account=True,
                              wire_house_confirmation={'confirmed':True,'account_name':'Wire Buyer','cents':6634},
                              new_customer={"name": "Wire Buyer", "street": "14 Buyer Street", "phone": "8035550100"})
        eid = order["entity_id"]
        self.assertTrue(order['wire_out_queued'])
        with closing(self.main.get_db()) as db:
            self.assertFalse(wire_out.fully_paid(db,eid))
            self.assertTrue(wire_out.house_send_approved(db,eid))
        self.send(eid)
        self.assertEqual(self.pos.get(self.owner,f'/api/order/{eid}')['financial']['due'],66.34)
        self.pos.post(self.owner, f"/api/collections/{eid}", {
            "method": "cash", "amount": "66.34", "request_key": "wire-house-collection-key"})
        with patch.object(fsn,'call_fsn') as vendor:
            wire_out.dispatch_paid(self.main,self.client)
            vendor.assert_not_called()

    def test_house_account_write_off_is_not_automatic_send_payment(self):
        order = self.checkout(payment_method="house_account", charge_to_house_account=True,
                              wire_house_confirmation={'confirmed':True,'account_name':'Write-off Buyer','cents':6634},
                              new_customer={"name": "Write-off Buyer", "street": "14 Buyer Street", "phone": "8035550100"})
        eid = order["entity_id"]
        with closing(self.main.get_rw()) as db,db:
            db.execute('UPDATE wire_out_orders SET house_send_approval=NULL WHERE entity_id=?',(eid,))
        self.pos.post(self.owner, f"/api/collections/{eid}/adjustments", {
            "kind": "write_off", "request_key": "wire-house-writeoff-key", "reason": "Uncollectible", "amount": "66.34"})
        with closing(self.main.get_db()) as db:
            self.assertFalse(wire_out.fully_paid(db, eid))
        with patch.object(fsn, "call_fsn") as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()

    def test_confirmed_house_account_sends_to_selected_florist_without_collecting_payment(self):
        eid = self.checkout(routing="florist", payment_method="house_account", charge_to_house_account=True,
            wire_house_confirmation={"confirmed": True, "account_name": "Selected Florist Buyer", "cents": 6634},
            new_customer={"name": "Selected Florist Buyer"})["entity_id"]
        with patch.object(fsn, "call_fsn", side_effect=[{"searchResult": [{"id": "221"}]},
                {"id": "4200", "order": self.fixture.fsn_order()}]) as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            wire_out.dispatch_paid(self.main, self.client)
        self.assertEqual(vendor.call_count, 2)  # eligibility lookup, then one send
        self.assertEqual(vendor.call_args.args[2]["receivingFloristId"], "221")
        self.assertEqual(self.row(eid)["state"], "sent")
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertEqual(detail["payments"], [])
        self.assertEqual(detail["financial"]["due"], 66.34)

    def test_unconfirmed_house_account_requires_confirmation_even_after_collection(self):
        eid = self.checkout(payment_method="house_account", charge_to_house_account=True,
            wire_house_confirmation={"confirmed": True, "account_name": "Unconfirmed Buyer", "cents": 6634},
            new_customer={"name": "Unconfirmed Buyer"})["entity_id"]
        # Represents a legacy ticket, or an approval invalidated by an edit.
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE wire_out_orders SET house_send_approval=NULL WHERE entity_id=?", (eid,))
        self.pos.post(self.owner, f"/api/collections/{eid}", {
            "method": "cash", "amount": "66.34", "request_key": "unconfirmed-wire-collection"})
        with closing(self.main.get_db()) as db:
            self.assertTrue(wire_out.fully_paid(db, eid))
            self.assertFalse(wire_out.send_authorized(db, eid))
            self.assertEqual(wire_out.list_states(db, [eid])[eid]["label"], "FSN · House Account confirmation required")
            self.assertTrue(wire_out.public(db, eid)["house_account"])
        preview = self.fixture.action(eid, "/review")
        with patch.object(fsn, "call_fsn") as vendor:
            error = self.fixture.action(eid, "/send", {"digest": preview["digest"]}, 409)
            self.assertIn("Confirm the House Account charge", error["error"])
            self.assertIn("No customer payment is required", error["error"])
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()

    def test_changing_unpaid_wire_to_house_requires_confirmation_then_queues_once(self):
        eid=self.checkout(new_customer={'name':'Wire Correction Buyer'})['entity_id']
        url=f'/api/order/{eid}/payment-type'
        view=self.pos.get(self.owner,url)
        self.assertTrue(view['wire_house_send_confirmation_required'])
        body={'method':'house_account','digest':view['digest'],'reason':'Customer requests account billing'}
        self.pos.post(self.owner,url,body,409)
        self.assertEqual(self.pos.get(self.owner,f'/api/order/{eid}')['payment_method'],'cash')
        confirmation={'confirmed':True,'account_name':view['buyer_name'],'cents':view['total_cents']}
        result=self.pos.post(self.owner,url,{**body,'wire_house_confirmation':confirmation})
        self.assertTrue(result['wire_out_queued'])
        self.send(eid)
        with patch.object(fsn,'call_fsn') as vendor:
            wire_out.dispatch_paid(self.main,self.client)
            vendor.assert_not_called()

    def test_house_approval_is_invalid_after_customer_or_amount_changes(self):
        eid=self.checkout(payment_method='house_account',charge_to_house_account=True,
            new_customer={'name':'Approved Wire Buyer'},wire_house_confirmation={
                'confirmed':True,'account_name':'Approved Wire Buyer','cents':6634})['entity_id']
        with closing(self.main.get_rw()) as db,db:
            db.execute('UPDATE orders SET grand_total=67 WHERE entity_id=?',(eid,))
        with patch.object(fsn,'call_fsn') as vendor:
            wire_out.dispatch_paid(self.main,self.client)
            vendor.assert_not_called()

    def test_unconfirmed_new_house_wire_rolls_back_order_and_account_charge(self):
        body={'payment_method':'house_account','charge_to_house_account':True,'order_type':'Phone / Wire Out',
            'channel_suffix':'Wire Out-HA','new_customer':{'name':'Needs Confirmation'},'recipient_name':'Test Recipient',
            'shipping_address':'10 Main Street\nColumbia, SC 29201','delivery_date':self.fixture.delivery,
            'items':[{'name':'Flowers','price':'20'}],'delivery_charge':0,
            'wire_out':{'provider':'fsn','routing':'auto','address':self.fixture.address,'phone':'8035550100'}}
        with closing(self.main.get_db()) as db:before=db.execute('SELECT count(*) FROM orders').fetchone()[0]
        with patch.object(fsn,'call_fsn') as vendor:
            error=self.pos.post(self.owner,'/api/orders',body,400)
            self.assertIn('Confirm',error['error']);vendor.assert_not_called()
        with closing(self.main.get_db()) as db:self.assertEqual(db.execute('SELECT count(*) FROM orders').fetchone()[0],before)

    def test_pending_removal_holds_dispatch_without_mutating_the_reviewed_wire_evidence(self):
        eid=self.paid()['entity_id']
        url=f'/api/order/{eid}/removal'
        view=self.pos.post(self.owner,url+'/preview',{})
        pending=self.pos.post(self.owner,url,{'action':'start','request_key':'wire-pending-removal','digest':view['digest'],'reason':'Cancel before send'})
        before=self.row(eid)
        with patch.object(fsn,'call_fsn') as vendor:
            wire_out.dispatch_paid(self.main,self.client)
            vendor.assert_not_called()
        self.assertEqual(self.row(eid),before)
        self.assertEqual(self.pos.post(self.owner,url+'/preview',{})['blockers'],[])
        self.pos.post(self.owner,url,{'action':'cancel','request_key':pending['workflow_key']})
        self.send(eid)

    def test_payment_does_not_dispatch_with_conflicting_header_or_after_cancellation(self):
        eid = self.paid()["entity_id"]
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET total_paid=1 WHERE entity_id=?", (eid,))
        with patch.object(fsn, "call_fsn") as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET total_paid=66.34,detail_status='Cancelled' WHERE entity_id=?", (eid,))
            db.execute("UPDATE wire_out_orders SET dispatch_after=0 WHERE entity_id=?", (eid,))
        with patch.object(fsn, "call_fsn") as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()

    def test_missing_provider_fields_block_payment_atomically(self):
        original = self.checkout()["entity_id"]
        for field, value in (("shipping_name", "Single"), ("delivery_date", None)):
            with closing(self.main.get_rw()) as db, db:
                db.execute(f"UPDATE orders SET {field}=? WHERE entity_id=?", (value, original))
            view = self.pos.get(self.owner, f"/api/order/{original}/payment-type")
            self.assertTrue(view["wire_issue"])
            self.pos.post(self.owner, f"/api/order/{original}/payment-type", {
                "digest": view["digest"], "reason": "Collect payment", "method": "cash", "mark_paid": True}, 400)
            with closing(self.main.get_db()) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM payments WHERE entity_id=?", (original,)).fetchone()[0], 0)
            with closing(self.main.get_rw()) as db, db:
                db.execute("UPDATE orders SET shipping_name='Test Recipient',delivery_date=? WHERE entity_id=?", (self.fixture.delivery, original))
        body = {"payment_method": "cash", "payment": {"method": "cash", "amount": "10.70"},
                "items": [{"name": "Roses", "price": "10"}], "delivery_charge": 0,
                "sender_name": "Buyer", "sender_address": "x", "sender_phone": "x", "recipient_name": "Single",
                "recipient_phone": "8035550100", "shipping_address": "10 Main Street\nColumbia, SC 29201",
                "order_type": "Phone / Wire Out", "channel_suffix": "Wire Out", "delivery_date": self.fixture.delivery,
                "wire_out": {"provider": "fsn", "routing": "auto", "address": self.fixture.address, "phone": "8035550100"}}
        with closing(self.main.get_db()) as db:
            before = db.execute("SELECT count(*) FROM orders").fetchone()[0]
        self.assertEqual(self.owner.post("/api/orders", json=body).status_code, 400)
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM orders").fetchone()[0], before)

    def test_upgrade_does_not_automatically_dispatch_legacy_paid_review_drafts(self):
        eid = self.paid()["entity_id"]
        with closing(self.main.get_rw()) as db, db:
            db.execute("DROP INDEX wire_out_dispatch_due")
            db.execute("ALTER TABLE wire_out_orders DROP COLUMN auto_send")
            db.execute("ALTER TABLE wire_out_orders DROP COLUMN dispatch_after")
            wire_out.migrate(db)
        self.assertEqual(self.row(eid)["auto_send"], 0)
        with patch.object(fsn, "call_fsn") as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()

    def test_lost_response_stays_uncertain_and_is_never_automatically_resent(self):
        eid = self.paid()["entity_id"]
        with patch.object(fsn, "call_fsn", side_effect=fsn.ResponseError("lost response")) as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            wire_out.dispatch_paid(self.main, self.client)
        self.assertEqual(vendor.call_count, 1)
        self.assertEqual(self.row(eid)["state"], "uncertain")

    def test_verified_missing_order_is_paused_until_corrected_and_explicitly_sent(self):
        eid = self.paid()["entity_id"]
        endpoint = f"/api/order/{eid}/wire-out"
        with patch.object(fsn, "call_fsn", side_effect=fsn.ResponseError("lost response")):
            wire_out.dispatch_paid(self.main, self.client)
        before = self.row(eid)
        self.pos.post(self.owner, endpoint, {"provider": "fsn", "routing": "auto",
            "address": self.fixture.address, "phone": "8035550100"}, 409)
        self.pos.post(self.owner, endpoint + "/verify", {"not_sent": True, "reason": "Checked FSN order history"})
        paused = self.row(eid)
        self.assertEqual((paused["state"], paused["auto_send"], paused["recovery_hold"]), ("ready", 0, 1))
        self.assertEqual(paused["attempt"], before["attempt"])
        self.assertEqual(json.loads(paused["submitted_preview"])["_original_wire"]["address"], before["address"])
        self.pos.post(self.owner, endpoint, {"provider": "fsn", "routing": "florist", "florist_id": "221",
            "florist_name": "Rose Shop", "address": self.fixture.address, "phone": "8035550100"})
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE wire_out_orders SET auto_send=1,dispatch_after=0 WHERE entity_id=?", (eid,))
        with patch.object(fsn, "call_fsn") as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()
        preview = self.pos.post(self.owner, endpoint + "/review", {})
        with patch.object(fsn, "call_fsn", side_effect=[{"searchResult": [{"id": "221"}]},
                {"id": "4200", "order": self.fixture.fsn_order()}]) as vendor:
            self.pos.post(self.owner, endpoint + "/send", {"digest": preview["digest"]})
            wire_out.dispatch_paid(self.main, self.client)
            self.assertEqual(vendor.call_count, 2)
        self.assertEqual((self.row(eid)["state"], self.row(eid)["recovery_hold"]), ("sent", 0))

    def test_found_original_order_can_be_linked_after_paused_routing_edits(self):
        eid = self.paid()["entity_id"]
        endpoint = f"/api/order/{eid}/wire-out"
        with patch.object(fsn, "call_fsn", side_effect=fsn.ResponseError("lost response")):
            wire_out.dispatch_paid(self.main, self.client)
        original = self.row(eid)
        self.pos.post(self.owner, endpoint + "/verify", {"not_sent": True, "reason": "Checked provider history"})
        self.pos.post(self.owner, endpoint, {"provider": "fsn", "routing": "florist", "florist_id": "221",
            "florist_name": "Rose Shop", "address": self.fixture.address, "phone": "8035550100"})
        with patch.object(fsn, "call_fsn", return_value={"order": self.fixture.fsn_order()}) as provider:
            result = self.pos.post(self.owner, endpoint + "/verify", {"remote_id": "4200"})
            self.assertEqual(result["remote_id"], "4200")
            self.assertEqual(provider.call_args.args[1], "RelayOrder.apiGetOrder")
        after = self.row(eid)
        self.assertEqual((after["state"], after["routing"], after["address"]), ("sent", original["routing"], original["address"]))
        with patch.object(fsn, "call_fsn") as provider:
            wire_out.dispatch_paid(self.main, self.client)
            provider.assert_not_called()

    def test_house_account_recovery_stays_paused_and_can_be_manually_sent(self):
        eid = self.checkout(payment_method="house_account", charge_to_house_account=True,
            wire_house_confirmation={"confirmed": True, "account_name": "Recovery Buyer", "cents": 6634},
            new_customer={"name": "Recovery Buyer"})["entity_id"]
        endpoint = f"/api/order/{eid}/wire-out"
        with patch.object(fsn, "call_fsn", side_effect=fsn.ResponseError("lost response")):
            wire_out.dispatch_paid(self.main, self.client)
        self.pos.post(self.owner, endpoint + "/verify", {"not_sent": True, "reason": "Provider checked"})
        detail = self.pos.get(self.owner, f"/api/order/{eid}")
        self.assertTrue(detail["wire_out"]["recovery_hold"])
        self.assertTrue(detail["wire_out"]["house_send_approved"])
        self.assertEqual(detail["financial"]["due"], 66.34)
        self.pos.post(self.owner, endpoint, {"provider": "fsn", "routing": "auto",
            "address": self.fixture.address, "phone": "8035550100"})
        with patch.object(fsn, "call_fsn") as provider:
            wire_out.dispatch_paid(self.main, self.client)
            provider.assert_not_called()
        preview = self.pos.post(self.owner, endpoint + "/review", {})
        with patch.object(fsn, "call_fsn", return_value={"id": "4200", "order": self.fixture.fsn_order()}) as provider:
            self.pos.post(self.owner, endpoint + "/send", {"digest": preview["digest"]})
            provider.assert_called_once()
        self.assertEqual(self.pos.get(self.owner, f"/api/order/{eid}")["financial"]["due"], 66.34)

    def test_replaced_canceled_house_wire_out_can_be_removed_after_provider_verification(self):
        eid = self.checkout(payment_method="house_account", charge_to_house_account=True,
            wire_house_confirmation={"confirmed": True, "account_name": "Replacement Buyer", "cents": 6634},
            new_customer={"name": "Replacement Buyer"})["entity_id"]
        endpoint = f"/api/order/{eid}"
        with patch.object(fsn, "call_fsn", side_effect=fsn.ResponseError("lost response")):
            wire_out.dispatch_paid(self.main, self.client)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE orders SET detail_status='Cancelled' WHERE entity_id=?", (eid,))
        preview = self.pos.post(self.owner, endpoint + "/removal/preview", {})
        self.assertEqual([block.get("action") for block in preview["blockers"]], ["wire_out"])
        with patch.object(fsn, "call_fsn") as provider:
            self.pos.post(self.owner, endpoint + "/wire-out/verify",
                          {"not_sent": True, "reason": "FSN confirmed original was not received"})
            preview = self.pos.post(self.owner, endpoint + "/removal/preview", {})
            self.assertEqual(preview["blockers"], [])
            self.assertEqual((preview["charge_cents"], preview["due_cleared_cents"], preview["refund_cents"]), (0, 0, 0))
            key = "remove-replaced-wire-out"
            pending = self.pos.post(self.owner, endpoint + "/removal",
                {"action": "start", "request_key": key, "digest": preview["digest"], "reason": "Replacement sent"})
            result = self.pos.post(self.owner, endpoint + "/removal",
                {"action": "complete", "request_key": key, "digest": pending["digest"]})
            wire_out.dispatch_paid(self.main, self.client)
            provider.assert_not_called()
        self.assertEqual(result["state"], "complete")
        self.assertTrue(self.pos.get(self.owner, endpoint)["removed"])

    def test_hourly_status_update_appears_on_order_list_and_delivery_notice_is_once_per_staff(self):
        eid = self.paid()["entity_id"]
        self.send(eid)
        now = int(time.time())
        with patch.object(wire_out.time, "time", return_value=now + 3590), patch.object(fsn, "call_fsn") as vendor:
            wire_out.poll(self.main, self.client)
            vendor.assert_not_called()
        with patch.object(wire_out.time, "time", return_value=now + 3601), patch.object(fsn, "call_fsn", return_value={"order": self.fixture.fsn_order("Complete")}) as vendor, patch.object(phone_notifications, "enqueue") as push:
            wire_out.poll(self.main, self.client)
            wire_out.poll(self.main, self.client)
            self.assertEqual(vendor.call_count, 1)
            self.assertEqual(push.call_count, 1)
        rows = self.pos.get(self.owner, "/api/orders")["rows"]
        self.assertEqual(next(row for row in rows if row["entity_id"] == eid)["wire_out_status"]["label"], "FSN · Delivered")
        response = self.pos.get(self.owner, f"/api/wire-out/updates?ids={eid}")
        self.assertEqual(len(response["deliveries"]), 1)
        event = response["deliveries"][0]["id"]
        self.pos.post(self.owner, "/api/wire-out/updates/acknowledge", {"ids": [event]})
        self.assertEqual(self.pos.get(self.owner, "/api/wire-out/updates")["deliveries"], [])
        other, _, _ = self.pos.add_staff("wire-viewer", [(1, "sales")])
        self.assertEqual(len(self.pos.get(other, "/api/wire-out/updates")["deliveries"]), 1)
        self.pos.post(other, "/api/staff/location", {"location_id": self.pos.branch}, 403)
        self.pos.post(self.owner, "/api/staff/location", {"location_id": self.pos.branch})
        scoped = self.pos.get(self.owner, f"/api/wire-out/updates?ids={eid}")
        self.assertEqual(scoped, {"statuses": {}, "deliveries": []})

    def test_late_old_response_cannot_regress_delivery_or_repeat_notification(self):
        eid = self.paid()["entity_id"]
        self.send(eid)
        with closing(self.main.get_db()) as db:
            old = wire_out.row_for(db, eid)
        with patch.object(fsn, "call_fsn", return_value={"order": self.fixture.fsn_order("Complete")}):
            wire_out.refresh_status(self.main, self.client, old)
        with patch.object(fsn, "call_fsn", return_value={"order": self.fixture.fsn_order("Processing")}):
            wire_out.refresh_status(self.main, self.client, old)
        self.assertEqual(self.row(eid)["remote_status"], "Complete")
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM wire_out_deliveries").fetchone()[0], 1)

    def test_restore_does_not_automatically_replay_a_paid_order_from_an_old_backup(self):
        eid = self.paid()["entity_id"]
        with closing(self.main.get_rw()) as db:
            db.executescript(Path("src/schema_reference.sql").read_text())
        backup = self.owner.get("/api/admin/backup/download?category=records")
        self.assertEqual(backup.status_code, 200)
        self.send(eid)
        with patch.object(fsn, "call_fsn", return_value={"order": self.fixture.fsn_order("Complete")}):
            with closing(self.main.get_db()) as db:
                row = wire_out.row_for(db, eid)
            wire_out.refresh_status(self.main, self.client, row)
        headers = {"Content-Type": "application/zip"}
        preview = self.owner.post("/api/admin/backup/preview", content=backup.content, headers=headers)
        self.assertEqual(preview.status_code, 200, preview.text)
        restore = self.owner.post("/api/admin/backup/restore?category=records", content=backup.content,
            headers={**headers, "X-POS-Restore": "replace", "X-POS-Backup-Digest": preview.json()["digest"]})
        self.assertEqual(restore.status_code, 200, restore.text)
        self.assertEqual(self.row(eid)["auto_send"], 0)
        with patch.object(fsn, "call_fsn") as vendor:
            wire_out.dispatch_paid(self.main, self.client)
            vendor.assert_not_called()
        with closing(self.main.get_db()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM wire_out_deliveries").fetchone()[0], 0)

    def test_hourly_failure_keeps_last_known_status_and_retries_next_hour(self):
        eid = self.paid()["entity_id"]
        self.send(eid)
        with closing(self.main.get_rw()) as db, db:
            db.execute("UPDATE wire_out_orders SET next_check=0 WHERE entity_id=?", (eid,))
        now = int(time.time())
        with patch.object(fsn, "call_fsn", side_effect=fsn.ResponseError("unavailable")) as vendor:
            wire_out.poll(self.main, self.client)
            wire_out.poll(self.main, self.client)
        self.assertEqual(vendor.call_count, 1)
        self.assertEqual(self.row(eid)["remote_status"], "Processing")
        self.assertGreaterEqual(self.row(eid)["next_check"], now + 3600)
