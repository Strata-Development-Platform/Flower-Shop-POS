"""Correct a POS ticket's payment classification without rewriting money received."""
from contextlib import closing
import hashlib
import json

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

if __package__:
    from . import gateway_checkout, customer_accounts, financials, order_refunds, payment_types, receivables, staff
    from .request_payloads import json_object
else:
    import gateway_checkout, customer_accounts, financials, order_refunds, payment_types, receivables, staff
    from request_payloads import json_object


def snapshot(db, eid):
    order = db.execute("SELECT * FROM orders WHERE entity_id=?", (eid,)).fetchone()
    payments = [dict(row) for row in db.execute("SELECT * FROM payments WHERE entity_id=? ORDER BY id", (eid,))]
    blocked = None
    if not order:
        raise ValueError("Order not found.")
    if order["source"] != "clone":
        blocked = "Imported payment evidence must be corrected through Accounting review."
    elif gateway_checkout.linked_order(db, eid):
        blocked = "Gateway-linked payments cannot be reclassified. Review the processor transaction first."
    elif order["payment_method"] == "fsn-provider":
        blocked = "FSN processes this order’s payment. Review it in the Wire Service ledger."
    elif order_refunds.removed(db, eid) or financials.is_cancelled(order["status"], order["detail_status"]):
        blocked = "Payment types cannot be changed on removed or canceled tickets."
    elif financials.is_house({**dict(order), "payment_method": "cash", "payment_method_print": "Cash",
                             "house_account_due_date": None}):
        blocked = "House-account ticket references require Accounting review before changing billing."
    elif len(payments) > 1 or any(row["source"] != "clone" for row in payments):
        blocked = "This ticket has multiple or imported payments. Review the individual payments in Accounting."
    elif any(financials.cents(row["amount"]) is None or financials.cents(row["amount"]) < 0 for row in payments):
        blocked = "This ticket’s payment amount needs Accounting review before its type can change."
    elif (db.execute("SELECT 1 FROM invoice_collections WHERE entity_id=?", (eid,)).fetchone()
          or db.execute("SELECT 1 FROM invoice_adjustments WHERE entity_id=?", (eid,)).fetchone()):
        blocked = "This ticket has account collections. Review its payments in Accounting."
    elif db.execute("SELECT 1 FROM checkout_refunds r JOIN payments p ON p.id=r.payment_id WHERE p.entity_id=?", (eid,)).fetchone():
        blocked = "This ticket has refunds. Review its payment and refund history in Accounting."
    elif (financials.cents(order["total_refunded"]) or 0) != 0:
        blocked = "This ticket has refunds. Review its payment and refund history in Accounting."
    linked = customer_accounts.order_links(db).get(eid, order["customer_id"])
    buyer = customer_accounts.links(db).get(linked, linked)
    digest = hashlib.sha256(json.dumps({"order": dict(order), "payments": payments, "buyer": buyer}, sort_keys=True).encode()).hexdigest()
    has_buyer = bool(buyer is not None and db.execute("SELECT 1 FROM customers WHERE customer_id=?", (buyer,)).fetchone())
    positive_payment = any((financials.cents(row["amount"]) or 0) > 0 for row in payments)
    header_paid = financials.cents(order["total_paid"])
    allow_house = not order["is_draft"] and has_buyer and not positive_payment and header_paid in (None, 0) and (
        (financials.cents(order["grand_total"]) or 0) > 0)
    buyer_row = db.execute("SELECT name FROM customers WHERE customer_id=?", (buyer,)).fetchone() if has_buyer else None
    ledger = financials.OrderLedger(db, entity_id=eid)
    entry = ledger.entries[eid]
    payable = (not blocked and not order["is_draft"] and not entry["house"] and entry["kind"] == "Invoice" and entry["included"]
               and not entry["flags"] and entry["due"] is not None and entry["due"] > 0)
    return order, payments, {"digest": digest, "blocked": blocked,
        "can_mark_paid": bool(payable), "due_cents": entry["due"],
        "buyer_name": buyer_row["name"] if buyer_row else None,
        "account_key": customer_accounts.account_key(buyer) if has_buyer else None,
        "method": payment_types.HOUSE if order["house_account_due_date"] else order["payment_method"],
        "label": payment_types.label(db, order["payment_method"]), "allow_house": allow_house,
        "has_payment": positive_payment or header_paid not in (None, 0), "buyer_id": buyer,
        "check_number": next((row["check_number"] for row in payments if row["check_number"]), None)}


def correct(pos, eid, body):
    reason = body.get("reason")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        return JSONResponse({"error": "Enter a correction reason of up to 500 characters."}, 400)
    mark_paid = body.get("mark_paid", False)
    if type(mark_paid) is not bool:
        return JSONResponse({"error": "Choose whether payment has been received."}, 400)
    with closing(pos.get_rw()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if pos.order_removal.pending(db,eid):
            return JSONResponse({'error':'Complete or cancel the pending removal before changing billing.'},409)
        order, payments, view = snapshot(db, eid)
        if view["blocked"]:
            return JSONResponse({"error": view["blocked"]}, 409)
        if body.get("digest") != view["digest"]:
            return JSONResponse({"error": "This ticket changed. Reload it before correcting the payment type."}, 409)
        try:
            method = payment_types.tender_code(body.get("method"))
            check_number = payment_types.check_number(body.get("check_number"), method)
            if method == payment_types.HOUSE:
                if not view["allow_house"]:
                    raise ValueError("House Account requires an unpaid ticket with a linked customer account.")
            else:
                method = payment_types.checkout_method(db, {"payment_method": method}, required=True)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, 400)
        if mark_paid:
            if method == payment_types.HOUSE or not view["can_mark_paid"]:
                return JSONResponse({"error": "Only a confirmed unpaid sale can be marked paid. Collect house-account payments from House accounts due using Apply payment."}, 409)
            if method=='credit_card' and getattr(pos,'cardpointe_environment',lambda:'production')()=='uat':
                return JSONResponse({'error':'Sandbox card payments must use verified sandbox checkout.'},409)
            if method=='credit_card' and getattr(pos,'cardpointe_production_enabled',lambda:False)():
                if not pos.cardpointe_activation_status()['allow_external'] or body.get('external_card_confirmed') is not True:
                    return JSONResponse({'error':'Use integrated card processing or an explicitly permitted external payment.'},409)
            if not db.execute("SELECT 1 FROM registers WHERE id=? AND location_id=? AND active=1",
                              (staff.CURRENT.get().register, staff.CURRENT.get().location)).fetchone():
                return JSONResponse({"error": "Select an active register before recording payment."}, 400)
        cash = {}
        if mark_paid:
            try:
                cash = pos.cash_tender.quote(method, view['due_cents'], body.get('cash_received'))
                pos.wire_out.payment_check(pos, db, eid)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, 400)
        label = payment_types.label(db, method)
        due = order["house_account_due_date"]
        if method == payment_types.HOUSE:
            relay=pos.wire_out.row_for(db,eid)
            if relay and relay['state']!='sent':
                try:
                    pos.wire_out.require_house_confirmation(db,eid,body.get('wire_house_confirmation'),customer_id=view['buyer_id'])
                    pos.wire_out.validate_payment(pos,db,eid)
                except ValueError as exc:
                    return JSONResponse({'error':str(exc)},409)
            day = financials.date_text(order["created_at"], utc=True)
            if not day:
                return JSONResponse({"error": "Review the ticket date before charging a house account."}, 409)
            due = due or financials.net_30_due_date(day)
        else:
            due = None
        unchanged = (order["payment_method"], order["payment_method_print"], order["house_account_due_date"]) == (method, label, due)
        before = {"method": order["payment_method"], "label": order["payment_method_print"],
                  "house_account_due_date": order["house_account_due_date"]}
        # Preserve payment IDs, amounts, original evidence and collection dates/registers.
        if method != payment_types.HOUSE:
            for payment in payments:
                reference = check_number if "check_number" in body and not mark_paid else payment["check_number"]
                db.execute("UPDATE payments SET method=?,check_number=? WHERE id=?", (method, reference, payment["id"]))
                if reference != payment["check_number"]:
                    pos.audit(db, "payments", payment["id"], "check_number", payment["check_number"], reference)
                pos.audit(db, "payments", payment["id"], "method", payment["method"], method)
        db.execute("UPDATE orders SET payment_method=?,payment_method_print=?,house_account_due_date=? WHERE entity_id=?",
                   (method, label, due, eid))
        if method == payment_types.HOUSE and order["customer_id"] != view["buyer_id"]:
            db.execute("UPDATE orders SET customer_id=? WHERE entity_id=?", (view["buyer_id"], eid))
            pos.audit(db, "orders", eid, "customer_id", order["customer_id"], view["buyer_id"])
        if mark_paid:
            entry = financials.OrderLedger(db, entity_id=eid).entries[eid]
            amount = view["due_cents"]
            paid_at = pos.now_iso()
            payment_id = db.execute("""INSERT INTO payments(entity_id,method,amount,note,source,collection_location_id,register_id,paid_at,check_number)
                VALUES (?,?,?,?,'clone',?,?,?,?)""", (eid, method, amount / 100, reason.strip(),
                    staff.CURRENT.get().location, staff.CURRENT.get().register, paid_at, check_number)).lastrowid
            pos.cash_tender.save(db, 'payments', payment_id, cash)
            db.execute("UPDATE orders SET total_paid=? WHERE entity_id=?", ((entry["paid"] + amount) / 100, eid))
            pos.audit(db, "payments", payment_id, "ticket_payment_received", None,
                      json.dumps({"entity_id": eid, "cents": amount, "method": method, "paid_at": paid_at, "reason": reason.strip(), "check_number": check_number}))
        if method == payment_types.HOUSE:
            # Prove the invoice is billable on the actual account before committing any correction.
            report = receivables.Receivables(db, financials.OrderLedger(db, entity_id=eid))
            invoice = report.invoice(eid)
            if not invoice or invoice["account_key"] != view["account_key"] or invoice["open_balance"] != view["due_cents"]:
                db.rollback()
                return JSONResponse({"error": "This ticket cannot be added to the customer’s statement. Review its buyer and balance in Accounting."}, 409)
        wire_queued=False
        if method==payment_types.HOUSE and pos.wire_out.row_for(db,eid):
            try:
                wire_queued=pos.wire_out.authorize_house_send(pos,db,eid,body.get('wire_house_confirmation'))
            except ValueError as exc:
                db.rollback()
                return JSONResponse({'error':str(exc)},409)
        if unchanged and not mark_paid and all(
                "check_number" not in body or payment["check_number"] == check_number for payment in payments):
            return {"ok": True, "unchanged": True, "account_key": view["account_key"], "buyer_name": view["buyer_name"],
                    "house_charged": method == payment_types.HOUSE,"wire_out_queued":wire_queued}
        after = {"method": method, "label": label, "house_account_due_date": due, "reason": reason.strip()}
        pos.audit(db, "orders", eid, "payment_type_correction", json.dumps(before), json.dumps(after))
        db.execute("INSERT INTO notes(entity_id,ts,kind,text,actor,source) VALUES (?,?,?,?,?,'clone')",
                   (eid, pos.now_iso(), "Payment type correction", f"{label}: {reason.strip()}", staff.actor()))
        pos.save_version(db, eid, staff.actor(), "payment_type_correction")
    return {"ok": True, **cash, "marked_paid": mark_paid, "house_charged": method == payment_types.HOUSE,
            "buyer_name": view["buyer_name"], "account_key": view["account_key"],"wire_out_queued":wire_queued}


def install(pos):
    @pos.app.get("/api/order/{eid}/payment-type")
    async def order_payment_type_preview(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        with closing(pos.get_db()) as db:
            db.execute("BEGIN")
            _, _, view = snapshot(db, eid)
            relay=pos.wire_out.row_for(db,eid)
            view['wire_house_send_confirmation_required']=bool(relay and relay['state']!='sent')
            view['total_cents']=financials.cents(db.execute('SELECT grand_total FROM orders WHERE entity_id=?',(eid,)).fetchone()[0])
            try:
                pos.wire_out.validate_payment(pos, db, eid)
                view["wire_issue"] = None
            except ValueError as exc:
                view["wire_issue"] = str(exc)
            types = payment_types.choices(db)
            types["rows"] = [row for row in types["rows"] if row["code"] != payment_types.HOUSE or view["allow_house"]]
        return {**view, "types": types}

    @pos.app.post("/api/order/{eid}/payment-type")
    async def order_payment_type_correct(eid: int, request: Request):
        if denied := await pos.guard(request):
            return denied
        return await run_in_threadpool(correct, pos, eid, await json_object(request))
